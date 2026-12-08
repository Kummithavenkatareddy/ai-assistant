"""
tests/hardening/test_g7_failure_classification.py

G7: Failure Classification Hardening.

Verifies:
- Known failure types map to their specific categories.
- Unknown/unrecognised errors default to ENVIRONMENT_FAILURE (not RECOVERABLE).
- No exception can cause a blind recovery loop via unknown mapping.
- Verifier exceptions are classified ENVIRONMENT_FAILURE.
- Existing known-recoverable cases (retry-later) still pass.
"""
import pytest
from execution.harness import classify_failure, FailureClassification


class TestKnownCategories:
    def test_user_input_required_clarification(self):
        assert classify_failure("User clarification required on bus time") == FailureClassification.USER_INPUT_REQUIRED

    def test_user_input_required_otp(self):
        assert classify_failure("OTP verification failed") == FailureClassification.USER_INPUT_REQUIRED

    def test_user_input_required_2fa(self):
        assert classify_failure("2FA required to proceed") == FailureClassification.USER_INPUT_REQUIRED

    def test_user_input_required_captcha(self):
        assert classify_failure("Captcha challenge presented") == FailureClassification.USER_INPUT_REQUIRED

    def test_permission_required_permission_keyword(self):
        assert classify_failure("Permission required for checkout payment") == FailureClassification.PERMISSION_REQUIRED

    def test_permission_required_unauthorized(self):
        assert classify_failure("Unauthorized access to resource") == FailureClassification.PERMISSION_REQUIRED

    def test_permission_required_forbidden(self):
        assert classify_failure("Forbidden action on secure endpoint") == FailureClassification.PERMISSION_REQUIRED

    def test_permission_required_payment(self):
        assert classify_failure("Payment method approval needed") == FailureClassification.PERMISSION_REQUIRED

    def test_provider_failure_gemini(self):
        assert classify_failure("Gemini API rate limit quota exceeded", "decision") == FailureClassification.PROVIDER_FAILURE

    def test_provider_failure_rate_limit(self):
        assert classify_failure("Rate limit hit for provider") == FailureClassification.PROVIDER_FAILURE

    def test_provider_failure_quota(self):
        assert classify_failure("Quota exhausted for API") == FailureClassification.PROVIDER_FAILURE

    def test_invalid_action_malformed_json(self):
        assert classify_failure("Malformed JSON missing field", "validation") == FailureClassification.INVALID_ACTION

    def test_invalid_action_stale_element(self):
        assert classify_failure("Stale or unobserved element ID", "validation") == FailureClassification.INVALID_ACTION

    def test_invalid_action_stage_validation(self):
        assert classify_failure("Some arbitrary error here", "validation") == FailureClassification.INVALID_ACTION

    def test_environment_failure_crashed(self):
        assert classify_failure("Browser process crashed unexpectedly") == FailureClassification.ENVIRONMENT_FAILURE

    def test_environment_failure_connection_refused(self):
        assert classify_failure("Connection refused to automation server") == FailureClassification.ENVIRONMENT_FAILURE

    def test_environment_failure_process_terminated(self):
        assert classify_failure("Subprocess process terminated unexpectedly") == FailureClassification.ENVIRONMENT_FAILURE

    def test_transient_temporary_timeout(self):
        assert classify_failure("Temporary connection timeout", "execution") == FailureClassification.TRANSIENT

    def test_transient_busy(self):
        assert classify_failure("Server is busy, try later") == FailureClassification.TRANSIENT

    def test_transient_retryable(self):
        assert classify_failure("Retryable error occurred") == FailureClassification.TRANSIENT

    def test_recoverable_retry_later(self):
        """Explicitly recoverable pattern: retry later."""
        assert classify_failure("Element obscured by dropdown, retry later") == FailureClassification.RECOVERABLE

    def test_recoverable_obscured_retry(self):
        """Explicitly recoverable pattern: retry + obscured."""
        assert classify_failure("retry needed, element obscured") == FailureClassification.RECOVERABLE

    def test_terminal_goal_failure_sold_out(self):
        assert classify_failure("No buses found for this date; all routes sold out") == FailureClassification.TERMINAL_GOAL_FAILURE

    def test_terminal_goal_failure_impossible(self):
        assert classify_failure("Goal is impossible to achieve") == FailureClassification.TERMINAL_GOAL_FAILURE

    def test_terminal_goal_failure_unavailable(self):
        assert classify_failure("Service unavailable for this route") == FailureClassification.TERMINAL_GOAL_FAILURE


class TestG7UnknownDefaultSafe:
    """G7: Unknown errors must NOT default to RECOVERABLE."""

    def test_g7_completely_unknown_error_is_not_recoverable(self):
        """The most critical G7 invariant: unknown error != RECOVERABLE."""
        result = classify_failure("Some completely unknown random error XYZ-9999")
        assert result != FailureClassification.RECOVERABLE, (
            "CRITICAL G7 VIOLATION: Unknown error classified as RECOVERABLE. "
            "This creates blind recovery loops."
        )

    def test_g7_unknown_error_is_environment_failure(self):
        """Unknown errors should map to ENVIRONMENT_FAILURE (safe non-recoverable)."""
        result = classify_failure("Xyzzy frobnicated the quux in dimension 5")
        assert result == FailureClassification.ENVIRONMENT_FAILURE, (
            f"Unknown error should be ENVIRONMENT_FAILURE, got {result}"
        )

    def test_g7_empty_string_is_not_recoverable(self):
        """Empty error string must not default to RECOVERABLE."""
        result = classify_failure("")
        assert result != FailureClassification.RECOVERABLE

    def test_g7_none_message_is_not_recoverable(self):
        """None error message must not default to RECOVERABLE."""
        result = classify_failure(None)  # type: ignore[arg-type]
        assert result != FailureClassification.RECOVERABLE

    def test_g7_gibberish_is_environment_failure(self):
        """Random gibberish must map to ENVIRONMENT_FAILURE."""
        for msg in [
            "!!!@#@##@",
            "12345678901234567890",
            "foobar baz qux norf",
            "something went wrong",  # generic but not specifically retryable
        ]:
            result = classify_failure(msg)
            assert result == FailureClassification.ENVIRONMENT_FAILURE, (
                f"msg='{msg}' should be ENVIRONMENT_FAILURE, got {result}"
            )

    def test_g7_environment_failure_blocks_recovery_loop(self):
        """
        Regression: verify that ENVIRONMENT_FAILURE does not trigger
        the same recovery path as RECOVERABLE at the _handle_failure level.

        This test validates the semantic contract: classify_failure for unknown
        errors returns ENVIRONMENT_FAILURE, which causes the harness to fail
        immediately rather than enter a retry loop.
        """
        # ENVIRONMENT_FAILURE is not RECOVERABLE, not TRANSIENT
        result = classify_failure("Totally unknown error abc-xyz")
        assert result not in {
            FailureClassification.RECOVERABLE,
            FailureClassification.TRANSIENT,
        }, (
            f"Unknown error {result!r} could enter a recovery loop — G7 violation"
        )

    def test_g7_no_bare_except_recoverable(self):
        """
        Validates classify_failure with various unknown error inputs never
        returns RECOVERABLE (simulating the 'except Exception: return RECOVERABLE'
        anti-pattern was removed).
        """
        unknown_inputs = [
            "mysterious exception from subsystem",
            "assertion failed in render thread",
            "null pointer in native code",
            "internal server error 500",
            "segmentation fault in automation layer",
            "unknown state transition at step 7",
            "unexpected None returned from tool",
        ]
        for msg in unknown_inputs:
            result = classify_failure(msg)
            assert result != FailureClassification.RECOVERABLE, (
                f"G7 VIOLATION: '{msg[:50]}' classified as RECOVERABLE — "
                "blind recovery loop risk"
            )


class TestVerifierExceptionClassification:
    """Verifier exceptions must be ENVIRONMENT_FAILURE, not RECOVERABLE."""

    def test_verifier_exception_is_environment_failure(self, tmp_path):
        """AgentHarness _verify_action: custom verifier that raises gives ENVIRONMENT_FAILURE."""
        import time
        from execution.harness import (
            AgentHarness,
            FailureClassification,
            VerificationResult,
        )
        from persistence.task_state_store import TaskStateStore
        from contracts.context import DecisionOutput

        db = str(tmp_path / "verif_test.db")
        store = TaskStateStore(db_path=db)
        from contracts.task_state import CanonicalTaskState, TaskStateEnum
        task = CanonicalTaskState(
            task_id="task_verif_g7",
            goal="Test verifier exception classification",
            session_id="s1",
            status=TaskStateEnum.CREATED.value,
        )
        store.save_canonical_task(task)
        store.transition_canonical_task("task_verif_g7", "RUNNING", "Test start")

        harness = AgentHarness(task_store=store)
        task_state = store.get_canonical_task("task_verif_g7")

        action = DecisionOutput(
            action="click",
            parameters={"tool": "browser", "operation": "click"},
            thought="Clicking button",
        )

        def bad_verifier(pre, post, task, result):
            raise RuntimeError("Verifier crashed unexpectedly")

        pre_obs = {"observation_id": "obs_001", "summary": "Before"}
        post_obs = {"observation_id": "obs_002", "summary": "After"}

        verif_result = harness._verify_action(
            action=action,
            pre_obs=pre_obs,
            post_obs=post_obs,
            task_state=task_state,
            tool_result={"success": True, "output": "done"},
            verifier=bad_verifier,
        )

        assert verif_result.failure_classification == FailureClassification.ENVIRONMENT_FAILURE, (
            f"Verifier exception should be ENVIRONMENT_FAILURE, got {verif_result.failure_classification}"
        )
        assert verif_result.verified is False
        assert verif_result.goal_success is False

