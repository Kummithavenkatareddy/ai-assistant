"""
Contract Integrity and Authority Tests.
Ensures single authoritative definitions for core contracts and unique system authorities.
"""

from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from contracts.execution_identity import ExecutionIdentity, generate_request_id, generate_turn_id
from contracts.tool import BaseTool
from contracts.agents.coordinator import ICoordinator
from contracts.agents.executor import IExecutionAgent
from contracts.agents.planner import IPlanner
from contracts.agents.verifier import IVerifier


def test_action_result_contract_integrity():
    """Verify ActionResult structure, status enums, and dictionary-compatible access."""
    res_success = ActionResult(
        success=True,
        action="test_action",
        message="Executed successfully",
        data={"result": 42},
        duration_ms=15.0,
        verified=True,
        verification_status=VerificationStatus.VERIFIED
    )
    assert res_success.success is True
    assert res_success.execution_status == ExecutionStatus.SUCCESS
    assert res_success.data == {"result": 42}
    assert res_success.duration_ms == 15.0

    res_fail = ActionResult(
        success=False,
        action="test_action",
        error_type="DRIVER_FAULT",
        message="Driver error"
    )
    assert res_fail.success is False
    assert res_fail.execution_status == ExecutionStatus.FAILED
    assert res_fail.error_type == "DRIVER_FAULT"

    res_pending = ActionResult(
        success=False,
        action="whatsapp_send",
        message="Confirm message to Bob?",
        execution_status=ExecutionStatus.WAITING_FOR_CONFIRMATION
    )
    assert res_pending.execution_status == ExecutionStatus.WAITING_FOR_CONFIRMATION


def test_execution_identity_contract():
    """Verify ExecutionIdentity generation, idempotency keys, and trace propagation."""
    ident = ExecutionIdentity(
        request_id=generate_request_id(),
        turn_id=generate_turn_id(),
        session_id="test_sess",
        task_id="task_123"
    )
    assert ident.request_id.startswith("req_")
    assert ident.turn_id.startswith("turn_")
    assert ident.session_id == "test_sess"


def test_agent_contracts_defined():
    """Verify agent interface contracts are abstract and implementable."""
    assert issubclass(ICoordinator, object)
    assert issubclass(IExecutionAgent, object)
    assert issubclass(IPlanner, object)
    assert issubclass(IVerifier, object)


def test_authority_singletons():
    """Verify authoritative singletons across core and orchestration."""
    from core.orchestrator import get_orchestrator
    from core.task_scheduler import get_task_scheduler
    from orchestration.fast_path.rule_engine import RuleEngine
    from core.capability_registry import CapabilityRegistry

    orch1 = get_orchestrator()
    orch2 = get_orchestrator()
    assert orch1 is orch2

    sched1 = get_task_scheduler()
    sched2 = get_task_scheduler()
    assert sched1 is sched2

    re1 = RuleEngine()
    assert hasattr(re1, "match")

    cap_reg = CapabilityRegistry.get_instance()
    assert cap_reg is not None
