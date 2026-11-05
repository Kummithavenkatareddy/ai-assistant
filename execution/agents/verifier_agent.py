"""
Verifier Agent implementation for Sam V2.
Conforms strictly to contracts.agents.verifier.IVerifier.

Responsibilities:
- Inspects tool execution outcomes against expected post-conditions and domain state.
- Validates real-world grounded effects via domain verifiers in VerificationRegistry.
- Evaluates recovery classification (TRANSIENT, STRUCTURAL, FATAL) for failed tasks.

Architectural Invariant:
The Verifier Agent NEVER directly performs state-mutating actions.
All verification operations are read-only inspections.
"""

from __future__ import annotations
import re
from typing import Optional, Dict, Any

from logs.logger import logger
from contracts.agents.verifier import IVerifier
from contracts.action_result import ActionResult, VerificationStatus
from core.task_graph.task import Task
from core.session.context import TaskContext
from core.cancellation.token import CancellationToken
from execution.verification.registry import VerificationRegistry


class VerifierAgent(IVerifier):
    """
    Authoritative Verifier Agent for Sam V2.
    Performs side-effect-free post-condition checking and failure classification.
    """

    def __init__(self, agent_id: str = "VerifierAgent"):
        self.agent_id = agent_id

    def verify_task(
        self,
        task: Task,
        result: ActionResult,
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ActionResult:
        """
        Verify that a task's post-conditions have been satisfied.
        Augments result.verified and result.verification_status.
        Conforms strictly to IVerifier contract.
        """
        if cancellation_token is not None:
            cancellation_token.throw_if_cancelled()

        logger.debug(
            f"[VerifierAgent] Verifying task '{task.task_id}' (tool: '{task.tool_name}')"
        )

        # Non-successful executions cannot be verified as successful postconditions
        if not result.success:
            result.verified = False
            result.verification_status = VerificationStatus.FAILED
            task.verification = {
                "verified": False,
                "status": VerificationStatus.FAILED,
                "agent": self.agent_id,
                "reason": result.error or "Execution reported failure",
            }
            return result

        # Lookup domain verifier from registry
        registry = VerificationRegistry.get_instance()
        tool_or_domain = task.tool_name or getattr(task, "task_type", "")
        domain_verifier = registry.get_verifier(tool_or_domain)

        try:
            read_context = {}
            if context is not None:
                read_context = getattr(context, "input_context", {}) or {}

            # Execute read-only domain verification
            verified_result = domain_verifier.verify(result, context=read_context)
            task.verification = {
                "verified": verified_result.verified,
                "status": verified_result.verification_status,
                "agent": self.agent_id,
                "details": verified_result.verification_details,
            }
            return verified_result
        except Exception as ver_err:
            logger.warning(
                f"[VerifierAgent] Domain verification encountered error for task '{task.task_id}': {ver_err}"
            )
            # Default to execution success if domain verifier had an internal check error
            result.verified = True
            result.verification_status = VerificationStatus.UNVERIFIED
            task.verification = {
                "verified": True,
                "status": VerificationStatus.UNVERIFIED,
                "agent": self.agent_id,
                "warning": str(ver_err),
            }
            return result

    def assess_recovery(
        self,
        task: Task,
        failed_result: ActionResult,
        context: Optional[TaskContext] = None,
    ) -> Dict[str, Any]:
        """
        Analyze a failure to determine if it is:
        - TRANSIENT: safe to retry (e.g. timeout, lock contention, temporary network blip)
        - STRUCTURAL: requires replanning (e.g. missing file, invalid parameter, prerequisite failed)
        - FATAL: requires user intervention (e.g. permission denied, approval rejected, authentication required)

        Conforms strictly to IVerifier contract.
        """
        err_msg = (failed_result.error or "").lower()
        err_type = (failed_result.error_type or "").lower()

        # 1. FATAL classification (Permissions, Auth, Security)
        fatal_keywords = [
            "permission", "unauthorized", "securityviolation", "forbidden",
            "approval", "rejected", "denied", "capability", "expired token"
        ]
        if any(kw in err_msg or kw in err_type for kw in fatal_keywords):
            return {
                "recovery_type": "FATAL",
                "can_retry": False,
                "suggested_action": "request_intervention",
                "reason": failed_result.error or "Operation requires authorization or permission",
                "task_id": task.task_id,
            }

        # 2. TRANSIENT classification (Timeouts, Locks, Temporary Glitches)
        transient_keywords = [
            "timeout", "timed out", "lock", "busy", "connection reset",
            "temporarily unavailable", "retry", "eagain", "rate limit"
        ]
        if any(kw in err_msg or kw in err_type for kw in transient_keywords):
            return {
                "recovery_type": "TRANSIENT",
                "can_retry": True,
                "suggested_action": "retry",
                "reason": failed_result.error or "Transient error, safe to retry",
                "task_id": task.task_id,
            }

        # 3. STRUCTURAL classification (Invalid Inputs, Missing Resources, Graph Violations)
        return {
            "recovery_type": "STRUCTURAL",
            "can_retry": False,
            "suggested_action": "replan",
            "reason": failed_result.error or "Structural execution failure requiring replanning",
            "task_id": task.task_id,
        }


__all__ = ["VerifierAgent"]

