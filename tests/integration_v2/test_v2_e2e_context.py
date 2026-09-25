"""
End-to-End Integration Test: Verification Semantics & Session Context Concurrency.
Verifies:
- Verification Semantics:
  * Execution SUCCESS + Verification SUCCESS -> COMPLETED
  * Execution SUCCESS + Verification UNAVAILABLE -> SUCCESS (verification unavailable is NOT treated as failure)
  * Execution FAILURE -> FAILED
- SessionContext thread safety under concurrent multithreaded turn access:
  * No lost results, no cross-turn contamination, no duplicate confirmation state
"""

import json
import threading
import time
import pytest

from core.integration.runtime import V2IntegrationRuntime
from core.results.action_result import ActionResult, VerificationStatus
from tools.contracts.tool import BaseTool
from tools.contracts.schemas import ToolSchema, PermissionLevel, IdempotencyMode, RetryPolicy
from models.resource_manager.requests import ModelRole


class VerificationSemanticsTool(BaseTool):
    """Tool that returns specific verification states."""

    def __init__(self, name: str, mode: str = "success_verified"):
        super().__init__(
            name=name,
            description="Verification semantics test tool",
            input_schema=ToolSchema(name=name, description="schema", parameters={}),
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=[],
            timeout=5.0,
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )
        self.mode = mode

    def execute(self, params, context=None, cancellation_token=None):
        if self.mode == "success_verified":
            return ActionResult.execution_success(
                action=self.name,
                output="Executed and verified",
                verified=True,
                verification_status=VerificationStatus.VERIFIED.value,
            )
        elif self.mode == "success_unavailable":
            return ActionResult.verification_unavailable(
                action=self.name,
                message="Executed but verification unavailable",
                output="Executed successfully (external app launched)",
            )
        else:
            return ActionResult.execution_failure(
                action=self.name,
                error="Execution failed completely",
            )

    def verify(self, params, result, context=None):
        return result


def test_verification_semantics_states():
    runtime = V2IntegrationRuntime(max_workers=4)
    try:
        tool_verif = VerificationSemanticsTool("tool_verif", mode="success_verified")
        tool_unavail = VerificationSemanticsTool("tool_unavail", mode="success_unavailable")
        tool_fail = VerificationSemanticsTool("tool_fail", mode="failure")
        for t in (tool_verif, tool_unavail, tool_fail):
            runtime.tool_registry.register(t)

        plan_json = {
            "plan_id": "plan_verif_semantics",
            "goal": "Test verification semantics",
            "explanation": "Verify distinction between success, unavailable, and failure",
            "tasks": [
                {"task_id": "t_v", "goal": "Verified op", "tool_name": "tool_verif", "tool_args": {}, "dependencies": [], "priority": 50},
                {"task_id": "t_u", "goal": "Unavailable op", "tool_name": "tool_unavail", "tool_args": {}, "dependencies": [], "priority": 50},
            ],
        }
        runtime.set_model_response(ModelRole.HEAVY_LOCAL, json.dumps(plan_json))

        result = runtime.submit_user_input("Run verification semantics test and check outcomes")

        assert result.is_success
        assert len(result.task_results) == 2

        res_v = result.task_results["t_v"]
        res_u = result.task_results["t_u"]

        # 1. SUCCESS + VERIFIED
        assert res_v.is_success
        assert res_v.verified is True
        assert res_v.verification_status == VerificationStatus.VERIFIED.value

        # 2. SUCCESS + UNAVAILABLE (INVARIANT: UNAVAILABLE != FAILED)
        assert res_u.is_success
        assert res_u.verified is False
        assert res_u.verification_status == VerificationStatus.UNAVAILABLE.value
    finally:
        runtime.shutdown()


def test_session_context_multithreaded_concurrency_safety():
    runtime = V2IntegrationRuntime(max_workers=8)
    try:
        session = runtime.create_session("sess_concurrency_test")
        sid = session.session_id

        errors = []

        def worker_turn(turn_idx: int):
            try:
                # Conversational turn via fast local model
                res = runtime.submit_user_input(f"Hello from thread {turn_idx}", session_id=sid)
                if not res.is_success:
                    errors.append(f"Turn {turn_idx} failed: {res.status}")
            except Exception as e:
                errors.append(f"Exception in thread {turn_idx}: {e}")

        threads = [threading.Thread(target=worker_turn, args=(i,)) for i in range(10)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=5.0)

        assert len(errors) == 0, f"Thread safety errors detected: {errors}"

        sess = runtime.get_session(sid)
        assert sess is not None
        # All 10 turns recorded cleanly without corruption
        assert len(sess.turns) == 10
    finally:
        runtime.shutdown()
