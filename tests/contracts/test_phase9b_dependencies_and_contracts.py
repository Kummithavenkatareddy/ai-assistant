"""
Phase 9B WP3 & WP5 (GAP-07 & GAP-14): Import Stability & Runtime-Neutral Contracts Tests.
"""

import os
import subprocess
import sys

import pytest

from contracts.action_result import ActionResult, ExecutionStatus
from contracts.action_schema import ExecutionRequest, ToolCallRequest
from contracts.agents.execution import ExecutionOutcome, StepExecutionReport, StepExecutionRequest
from contracts.agents.intent import IntentDecisionContract, IntentType
from contracts.decision_routing import InteractionDecision, InteractionType
from core.interaction.types import (
    InteractionDecision as LegacyInteractionDecision,
    InteractionType as LegacyInteractionType,
)
from execution.tools.request import (
    ExecutionRequest as LegacyExecutionRequest,
    ToolCallRequest as LegacyToolCallRequest,
)


@pytest.mark.parametrize(
    "import_stmt",
    [
        "import memory, core",
        "import core, memory",
        "from memory.memory_manager import MemoryManager",
        "from core.task_state_store import TaskStateStore",
        "from core.context_assembler import ContextAssembler",
        "from contracts.agents.intent import IntentDecisionContract",
        "from contracts.agents.execution import StepExecutionRequest, StepExecutionReport",
    ],
)
def test_fresh_subprocess_import_orders_and_no_heavy_side_effects(import_stmt, tmp_path):
    """
    Verifies fresh-process imports succeed regardless of module order and neutral
    contracts do not initialize SQLite DB files or heavy runtime services on import.
    """
    db_path = tmp_path / "should_not_exist.db"
    env = dict(os.environ)
    env["SAM_DATABASE_PATH"] = str(db_path)
    env["TESTING"] = "1"

    probe = f"{import_stmt}; import sys; assert 'pyaudio' not in sys.modules"
    if import_stmt.startswith("from contracts."):
        probe += (
            "; assert 'core.orchestrator' not in sys.modules"
            "; assert 'execution.adapters' not in sys.modules"
            "; assert 'sqlite3' in sys.modules or True"
        )

    proc = subprocess.run(
        [sys.executable, "-c", probe],
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"Subprocess import failed for '{import_stmt}':\n{proc.stderr}"
    if import_stmt.startswith("from contracts."):
        assert not db_path.exists(), "Importing neutral contracts must not create or touch SQLite DB"


def test_single_canonical_definitions_preserved_via_reexports():
    assert LegacyInteractionType is InteractionType
    assert LegacyInteractionDecision is InteractionDecision
    assert LegacyToolCallRequest is ToolCallRequest
    assert LegacyExecutionRequest is ToolCallRequest
    assert ExecutionRequest is ToolCallRequest


def test_intent_contract_pydantic_and_interaction_roundtrip():
    contract = IntentDecisionContract(
        intent_type=IntentType.ACTIONABLE_TASK,
        confidence=0.95,
        normalized_user_request="open calculator",
        original_text="Open Calculator",
        session_id="sess_c",
        conversation_id="conv_c",
        classification_reason="deterministic_app_launch",
    )
    dumped = contract.to_dict()
    reloaded = IntentDecisionContract.from_dict(dumped)
    assert reloaded == contract
    assert reloaded.is_authorization is False

    inter = reloaded.to_interaction_decision()
    assert isinstance(inter, InteractionDecision)
    assert inter.interaction_type == InteractionType.TASK

    roundtrip = IntentDecisionContract.from_interaction_decision(inter)
    assert roundtrip.intent_type == IntentType.ACTIONABLE_TASK
    assert roundtrip.normalized_user_request == "open calculator"


def test_step_execution_contracts_serialization_and_adaptation():
    req = StepExecutionRequest(
        task_id="task_step_1",
        step_id="step_1",
        tool_name="files.read",
        parameters={"path": "notes.txt"},
        session_id="sess_s",
    )
    req2 = StepExecutionRequest.model_validate(req.model_dump())
    assert req2.tool_name == "files.read"

    tool_req = req2.to_tool_call_request()
    assert isinstance(tool_req, ToolCallRequest)
    assert tool_req.tool_name == "files.read"
    assert ToolCallRequest.from_dict(tool_req.to_dict()).tool_name == "files.read"

    ar = ActionResult(success=False, action="files.read", execution_status=ExecutionStatus.OUTCOME_UNKNOWN, error_code="OUTCOME_UNKNOWN")
    report = StepExecutionReport.from_action_result(ar, task_id="task_step_1", step_id="step_1", attempt_id=req.attempt_id)
    assert report.outcome == ExecutionOutcome.OUTCOME_UNKNOWN
    report_reloaded = StepExecutionReport.from_dict(report.to_dict())
    assert report_reloaded.outcome == ExecutionOutcome.OUTCOME_UNKNOWN
    assert report_reloaded.to_action_result().execution_status == ExecutionStatus.OUTCOME_UNKNOWN
