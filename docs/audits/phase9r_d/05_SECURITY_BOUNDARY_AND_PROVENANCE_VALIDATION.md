# Phase 9R-D — Security Boundary & Provenance Validation (`05`)

---

## 1. Execution & Verification Boundary Enforcements

| Invariant | Implementation Path | Observed Test / Acceptance Evidence |
| :--- | :--- | :--- |
| **`BaseTool.execute` single template** | `execution/tools/base.py` (`0` subclass `execute()` overrides; `confirmed`/`_confirmed` raises `SecurityViolationError`) | `test_phase9r_c5_basetool_template.py`, `test_step_execution_request_rejects_nested_and_post_mutation_bypass` |
| **Forged metadata stripping & depth limits** | `interaction/input_pipeline.py:_UNTRUSTED_CONTROL_METADATA_KEYS`, `StepExecutionRequest`, `ToolCallingLayer` | `test_step_execution_request_nested_depth_exceeded_fails_closed`, `test_tool_calling_layer_rejects_extended_forbidden_flags`, `ACC-05` |
| **Fail-closed default verification** | `contracts/tool.py:ToolContract.verify` -> `VerificationStatus.UNAVAILABLE`, `verified=False` | `test_tool_contract_default_verify_never_claims_verified`, `ACC-04` |
| **Pure security risk policy** | `security/terminal_policy.py` & `security/permission_manager.py` (no driver/subprocess imports) | `test_architecture_rules.py`, `test_permission_boundary_9rc0.py` |
| **Cross-session & tampered-digest approval rejection** | `security/approval_manager.py` + `Orchestrator.resolve_approval` | `test_approval_resumption_cross_session_and_argument_tamper_rejected` |

---

## 2. Terminal & WhatsApp Provenance End-to-End Validation

1. **Terminal Execution & Verification (`capabilities/terminal/`):**
   - `TerminalExecuteTool._do_execute` attaches explicit integer `exit_code`, `returncode`, and boolean `completed`.
   - `TerminalVerifier.verify` passes all `10` deterministic scenarios (`test_terminal_verifier_all_10_correctness_scenarios`, `ACC-06..07`): integer `0` -> `VERIFIED`; nonzero / conflicting exit codes / bool / non-dict / forged `tool_reported_verified` / failed `postcondition_check` -> `FAILED`; missing completion evidence with stdout / timeout / cancellation -> `UNAVAILABLE`.
2. **WhatsApp Provenance & Group Confirmation (`capabilities/whatsapp/`):**
   - `WhatsAppSendMessageTool._do_execute` rejects contradictory `_resolved_identity` vs `pre_resolved_identity` (`InvalidRecipientError`, `0` driver calls).
   - `WhatsAppVerifier.verify` enforces recipient & `group_jid` matching (`DESTINATION_MISMATCH`).
   - Full canonical E2E (`test_whatsapp_end_to_end_approved_resource_and_single_execution`, `ACC-09`): initial call -> `ConfirmationRequiredError` (`0` driver sends) -> tampered payload rejected (`0` sends) -> exact approved payload executes once (`1` send, `VERIFIED`) -> replay rejected (`call_count == 1`).
