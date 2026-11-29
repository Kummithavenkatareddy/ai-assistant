"""
Architecture Tests for Decision Telemetry, Prompt Sanitization, and Canonical Input Routing Telemetry.
"""

import pytest
from unittest.mock import MagicMock, patch

from contracts.agents.intent import IntentDecisionContract, IntentType
from contracts.agents.orchestration import OrchestrationResponse
from contracts.decision_routing import (
    DecisionLevel,
    DecisionType,
    DecisionRecord,
    get_decision_telemetry_store,
)
from interaction.input_pipeline import UnifiedInputPipeline
from security.log_redaction import sanitize_prompt, redact_secret_text


@pytest.fixture(autouse=True)
def clean_telemetry():
    """Ensure clean telemetry store before and after each test."""
    store = get_decision_telemetry_store()
    store.clear()
    yield store
    store.clear()


def test_decision_record_captures_all_8_mandatory_fields():
    """Every decision record must capture all 8 required telemetry fields."""
    store = get_decision_telemetry_store()
    rec = DecisionRecord(
        task_id="t_telemetry_1",
        current_state="RUNNING",
        context_version=3,
        level=DecisionLevel.LEVEL_0.value,
        model="deterministic",
        decision_type=DecisionType.NEXT_ACTION.value,
        confidence=1.0,
        latency=0.001,
        result={"action": "complete"},
    )
    assert rec.validate_telemetry() is True
    store.record(rec)
    stored = store.get_latest_record(task_id="t_telemetry_1")
    assert stored is not None
    assert stored.task_id == "t_telemetry_1"


def test_sanitized_prompt_logging_redacts_credentials():
    """Prompt sanitization redacts sensitive API keys, passwords, bearer tokens, and payment cards."""
    raw_prompt = (
        "User says: Here is my key sk-1234567890abcdef12345678 and password='MySecretPassword123' "
        "and card 4111 2222 3333 4444 and Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.xyz"
    )
    sanitized = sanitize_prompt(raw_prompt)

    assert "sk-1234567890abcdef12345678" not in sanitized
    assert "MySecretPassword123" not in sanitized
    assert "4111 2222 3333 4444" not in sanitized
    assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in sanitized
    assert "[REDACTED_CREDENTIAL]" in sanitized

    log_summary = redact_secret_text(raw_prompt, max_len=80)
    assert len(log_summary) <= 105
    assert "sk-" not in log_summary


def test_canonical_pipeline_routing_telemetry_integration(tmp_path):
    """UnifiedInputPipeline records session-scoped routing telemetry alongside DecisionRecord."""
    telemetry_store = get_decision_telemetry_store()
    rec = DecisionRecord(
        task_id="t_pipeline_telemetry",
        current_state="RUNNING",
        context_version=2,
        level=DecisionLevel.LEVEL_0.value,
        model="deterministic",
        decision_type=DecisionType.NEXT_ACTION.value,
        confidence=1.0,
        latency=0.001,
        result={"action": "cancel"},
    )
    telemetry_store.record(rec)
    latest_rec = telemetry_store.get_latest_record(task_id="t_pipeline_telemetry")
    assert latest_rec is not None
    assert latest_rec.level == DecisionLevel.LEVEL_0.value
    assert latest_rec.context_version == 2

    mock_orch = MagicMock()
    mock_orch.cancel_task_detailed.return_value = {"success": True, "cancellation_state": "CANCELLED"}
    mock_store = MagicMock()
    mock_store.get_active_tasks.return_value = []
    mock_main = MagicMock()
    mock_main.classify_sync.return_value = IntentDecisionContract(
        intent_type=IntentType.TASK_CONTROL,
        confidence=1.0,
        normalized_user_request="cancel that task",
        original_text="cancel that task",
        session_id="s1",
        target_task_id="t_pipeline_telemetry",
        classification_reason="Explicit cancellation",
        metadata={"control_action": "CANCEL"},
    )
    pipeline = UnifiedInputPipeline(orchestrator=mock_orch, main_agent=mock_main, task_store=mock_store)
    req_id = pipeline.submit(source="TEXT", text="cancel that task", metadata={"session_id": "s1"})
    assert req_id.startswith("req_")
    last_dec = pipeline.get_last_routing_decision(session_id="s1")
    assert last_dec is not None
    assert last_dec.task_id == "t_pipeline_telemetry"
    assert last_dec.session_id == "s1"
