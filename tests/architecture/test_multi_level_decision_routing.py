"""
Architecture & Verification Tests for Phase 9:
MULTI-LEVEL DECISION MODEL ROUTING.

Verifies:
1. LEVEL 0 — Deterministic logic for obvious cases (zero LLM / zero model inference).
2. LEVEL 1 — Laya small local model for bounded decisions:
   - task relationship classification
   - pending-user-input matching
   - simple next-action selection
   - browser element/action decisions
   - continue/wait/recover classification
3. LEVEL 2 — External large LLM for:
   - complex planning
   - ambiguous reasoning
   - complex workflow decomposition
   - difficult recovery
   - broad language reasoning
4. Invariant: Laya must NEVER become authoritative task state.
5. Invariant: External provider routing must fail over immediately on provider errors.
6. Invariant: Do NOT repeatedly retry the same failed provider (cooldown enforcement).
7. Invariant: Every model decision must record all 8 telemetry fields:
   - task_id
   - current_state
   - context_version
   - model
   - decision_type
   - confidence
   - latency
   - result
8. Invariant: Do not log sensitive prompt content unnecessarily (sanitized logging).
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from contracts.decision_routing import (
    DecisionLevel,
    DecisionType,
    DecisionRecord,
    DecisionTelemetryStore,
    get_decision_telemetry_store,
)
from contracts.task_state import (
    CanonicalTaskState,
    TaskStateEnum,
)
from core.multi_level_decision_router import (
    MultiLevelDecisionRouter,
    DeterministicDecisionHead,
    LayaDecisionHead,
    ExternalLLMDecisionHead,
    sanitize_prompt,
    safe_log_prompt,
)
from core.conversation_task_router import (
    ConversationTaskRouter,
    RoutingClassification,
)


@pytest.fixture(autouse=True)
def clean_telemetry():
    """Ensure clean telemetry store before and after each test."""
    store = get_decision_telemetry_store()
    store.clear()
    yield store
    store.clear()


# =============================================================================
# 1. LEVEL 0: Deterministic Fast-Path Tests
# =============================================================================

def test_level_0_deterministic_obvious_task_relationships():
    """Obvious commands (cancel, pause, resume, continue, greeting) resolve deterministically at Level 0."""
    router = MultiLevelDecisionRouter()
    active_task = CanonicalTaskState(task_id="task_bus_1", goal="Book bus ticket", status=TaskStateEnum.RUNNING.value)

    # 1. Cancel
    res, rec = router.classify_task_relationship("cancel that task", active_tasks=[active_task])
    assert res["classification"] == "CANCEL_TASK"
    assert rec.level == DecisionLevel.LEVEL_0.value
    assert rec.model == "deterministic"
    assert rec.confidence >= 0.85

    # 2. Pause
    res, rec = router.classify_task_relationship("pause", active_tasks=[active_task])
    assert res["classification"] == "PAUSE_TASK"
    assert rec.level == DecisionLevel.LEVEL_0.value

    # 3. Resume
    paused_task = CanonicalTaskState(task_id="task_bus_1", goal="Book bus ticket", status=TaskStateEnum.PAUSED.value)
    res, rec = router.classify_task_relationship("resume", active_tasks=[paused_task])
    assert res["classification"] == "RESUME_TASK"
    assert rec.level == DecisionLevel.LEVEL_0.value

    # 4. Continue
    res, rec = router.classify_task_relationship("continue", active_tasks=[active_task])
    assert res["classification"] == "CONTINUE_ACTIVE_TASK"
    assert rec.level == DecisionLevel.LEVEL_0.value

    # 5. Direct confirmation to pending question
    active_task.pending_question = "Should I proceed with the booking?"
    res, rec = router.classify_task_relationship("yes", active_tasks=[active_task])
    assert res["classification"] == "ANSWER_PENDING_TASK"
    assert rec.level == DecisionLevel.LEVEL_0.value
    assert rec.confidence >= 0.95


def test_level_0_deterministic_pending_input_matching():
    """Exact slot values (booleans, digits, exact dates) match at Level 0 without model invocation."""
    router = MultiLevelDecisionRouter()
    task = CanonicalTaskState(task_id="t_slot_1", goal="Fill form", status=TaskStateEnum.WAITING_FOR_USER.value)

    # Boolean match
    res, rec = router.match_pending_user_input("yes", "Confirm seat?", task_state=task)
    assert res["matched"] is True
    assert res["value"] is True
    assert rec.level == DecisionLevel.LEVEL_0.value
    assert rec.model == "deterministic"

    # Number match
    res, rec = router.match_pending_user_input("2", "Select option 1 or 2", task_state=task)
    assert res["matched"] is True
    assert res["value"] == 2
    assert rec.level == DecisionLevel.LEVEL_0.value

    # Date match
    res, rec = router.match_pending_user_input("2026-10-10", "Which date?", task_state=task)
    assert res["matched"] is True
    assert res["value"] == "2026-10-10"
    assert rec.level == DecisionLevel.LEVEL_0.value


def test_level_0_deterministic_next_action_and_lifecycle():
    """Milestone completion and mandatory user-presence actions resolve deterministically at Level 0."""
    router = MultiLevelDecisionRouter()
    task = CanonicalTaskState(task_id="t_action_1", current_milestone="COMPLETE")

    # Complete milestone
    res, rec = router.select_next_action({"current_milestone": "COMPLETE"}, task_state=task)
    assert res["action"] == "COMPLETE"
    assert rec.level == DecisionLevel.LEVEL_0.value

    # Payment page -> WAIT_FOR_USER
    res, rec = router.select_next_action({"current_milestone": "PAYMENT"}, task_state=task)
    assert res["action"] == "WAIT_FOR_USER"
    assert rec.level == DecisionLevel.LEVEL_0.value

    # Lifecycle: Goal success verified -> COMPLETE
    res, rec = router.classify_continue_wait_recover({"goal_success": True}, task_state=task)
    assert res["decision"] == "COMPLETE"
    assert rec.level == DecisionLevel.LEVEL_0.value

    # Lifecycle: Retry limit exceeded -> FAILED
    task.retry_count = 3
    res, rec = router.classify_continue_wait_recover({"goal_success": False}, task_state=task)
    assert res["decision"] == "FAILED"
    assert rec.level == DecisionLevel.LEVEL_0.value


# =============================================================================
# 2. LEVEL 1: Laya Small Local Model Bounded Decisions
# =============================================================================

def test_level_1_laya_bounded_task_relationship_classification():
    """Laya handles bounded conversational decisions (e.g. slot answering, active modifications)."""
    router = MultiLevelDecisionRouter()
    task = CanonicalTaskState(
        task_id="t_bus_2",
        goal="Nellore to Bangalore bus booking",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which date should I search?",
    )

    # 1. Answer date question
    res, rec = router.classify_task_relationship("October 10.", active_tasks=[task])
    assert res["classification"] == "ANSWER_PENDING_TASK"
    assert rec.level == DecisionLevel.LEVEL_1.value
    assert "laya" in rec.model.lower()
    assert rec.confidence >= 0.70

    # 2. Modify active task parameter
    res, rec = router.classify_task_relationship("Actually use Bangalore Majestic.", active_tasks=[task])
    assert res["classification"] == "MODIFY_ACTIVE_TASK"
    assert rec.level == DecisionLevel.LEVEL_1.value
    assert "laya" in rec.model.lower()


def test_level_1_laya_bounded_pending_input_matching():
    """Laya extracts natural-language slot values when deterministic rules yield."""
    router = MultiLevelDecisionRouter()
    task = CanonicalTaskState(task_id="t_laya_input", pending_question="Which date do you prefer?")

    # Natural language date: "October 10"
    res, rec = router.match_pending_user_input("October 10", "Which date do you prefer?", task_state=task)
    assert res["matched"] is True
    assert "october 10" in res["value"].lower()
    assert rec.level == DecisionLevel.LEVEL_1.value
    assert "laya" in rec.model.lower()

    # Natural language contact selection: "the second Reddy"
    res, rec = router.match_pending_user_input("the second Reddy", "Which contact should I send to?", task_state=task)
    assert res["matched"] is True
    assert res["value"] == "second"
    assert rec.level == DecisionLevel.LEVEL_1.value


def test_level_1_laya_browser_element_action_selection():
    """Laya selects grounded browser element ID for standard interactions."""
    router = MultiLevelDecisionRouter()
    context = {
        "goal": "Search available buses",
        "candidate_elements": [
            {"element_id": "btn_search_42", "role": "button", "text": "Search Buses"},
            {"element_id": "lnk_cancel_1", "role": "link", "text": "Cancel"},
        ]
    }
    res, rec = router.select_browser_action(context)
    assert res["action_type"] == "CLICK"
    assert res["element_id"] == "btn_search_42"
    assert rec.level == DecisionLevel.LEVEL_1.value
    assert "laya" in rec.model.lower()


def test_level_1_laya_continue_wait_recover_classification():
    """Laya classifies loop progression for verified tool success and recoverable errors."""
    router = MultiLevelDecisionRouter()
    task = CanonicalTaskState(task_id="t_loop_prog", retry_count=1)

    # Tool success -> CONTINUE
    res, rec = router.classify_continue_wait_recover(
        {"tool_success": True, "milestone_success": False},
        task_state=task
    )
    assert res["decision"] == "CONTINUE"
    assert rec.level == DecisionLevel.LEVEL_1.value

    # Transient error -> RECOVER
    res, rec = router.classify_continue_wait_recover(
        {"tool_success": False, "failure_classification": "transient"},
        task_state=task
    )
    assert res["decision"] == "RECOVER"
    assert rec.level == DecisionLevel.LEVEL_1.value


# =============================================================================
# 3. CRITICAL INVARIANT: Laya Never Becomes Authoritative Task State
# =============================================================================

def test_laya_never_becomes_authoritative_task_state():
    """Laya produces decision proposals only and NEVER mutates CanonicalTaskState directly."""
    router = MultiLevelDecisionRouter()
    initial_task = CanonicalTaskState(
        task_id="t_auth_invariant",
        goal="Book bus",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which date?",
        context_version=1,
    )

    # Invoke Laya classification
    res, rec = router.classify_task_relationship("October 10.", active_tasks=[initial_task])
    assert res["classification"] == "ANSWER_PENDING_TASK"

    # Verify initial task state is UNCHANGED by Laya
    assert initial_task.status == TaskStateEnum.WAITING_FOR_USER.value
    assert initial_task.context_version == 1
    assert initial_task.pending_question == "Which date?"

    # Authoritative mutation occurs ONLY through explicit state method
    initial_task.resume_from_user("October 10.")
    assert initial_task.status == TaskStateEnum.RUNNING.value
    assert initial_task.context_version == 2
    assert initial_task.pending_user_input == "October 10."


# =============================================================================
# 4. LEVEL 2: External Large LLM Escalation & Immediate Failover
# =============================================================================

def test_level_2_external_llm_complex_planning():
    """Complex planning and workflow decomposition escalate to Level 2 External LLM."""
    mock_invoker = MagicMock(return_value={"steps": ["1. Search", "2. Filter", "3. Select seat"]})
    router = MultiLevelDecisionRouter(
        external_head=ExternalLLMDecisionHead(custom_invoker=mock_invoker)
    )

    task = CanonicalTaskState(task_id="t_plan_1", goal="Decompose complex booking workflow")
    res, rec = router.plan_or_decompose_workflow(
        "Decompose bus booking across multiple booking sites with price comparison",
        task_state=task
    )

    assert mock_invoker.called
    assert rec.level == DecisionLevel.LEVEL_2.value
    assert rec.decision_type == DecisionType.COMPLEX_PLANNING.value


def test_level_2_immediate_failover_on_provider_error():
    """External provider routing fails over immediately on provider errors without retrying failed provider."""
    # Setup mock where Provider 1 raises 429 RateLimit and Provider 2 succeeds
    attempts = []

    def mock_generate_chat(*args, **kwargs):
        provider = kwargs.get("provider", "unknown")
        attempts.append(provider)
        if provider == "openrouter":
            raise RuntimeError("HTTP 429: Too Many Requests (Rate limit exceeded)")
        if provider == "gemini":
            return {"model": "gemini-2.5-pro", "text": "Plan successfully generated"}
        raise RuntimeError("Unexpected provider")

    with patch("providers.llm.gateway.generate_chat", side_effect=mock_generate_chat):
        external_head = ExternalLLMDecisionHead(provider_order=["openrouter", "gemini", "openai"])
        res, model, lat = external_head.reason("Generate complex plan", task_id="t_failover_test")

        # Must have failed over immediately to gemini
        assert attempts == ["openrouter", "gemini"]
        assert "gemini" in model
        assert res["content"] == "Plan successfully generated"
        # openrouter must now be in cooldown
        assert external_head.is_provider_available("openrouter") is False


def test_level_2_no_repeated_retry_of_failed_provider():
    """Do NOT repeatedly retry the same failed provider while in cooldown."""
    attempts = []

    def mock_generate_chat(*args, **kwargs):
        provider = kwargs.get("provider", "unknown")
        attempts.append(provider)
        if provider == "openrouter":
            raise RuntimeError("HTTP 500: Internal Server Error")
        if provider == "gemini":
            return {"model": "gemini-2.5-pro", "text": "Plan response"}
        raise RuntimeError("Unexpected provider")

    with patch("providers.llm.gateway.generate_chat", side_effect=mock_generate_chat):
        external_head = ExternalLLMDecisionHead(provider_order=["openrouter", "gemini", "openai"])

        # Call 1: openrouter fails, fails over to gemini
        external_head.reason("Call 1", task_id="t_no_retry_1")
        assert attempts == ["openrouter", "gemini"]

        # Call 2: openrouter is in cooldown and MUST NOT be attempted
        attempts.clear()
        external_head.reason("Call 2", task_id="t_no_retry_2")
        assert attempts == ["gemini"]  # openrouter was skipped!


# =============================================================================
# 5. Telemetry & Decision Record Guarantees (All 8 Fields)
# =============================================================================

def test_decision_record_captures_all_8_mandatory_fields():
    """Every decision record must capture all 8 required telemetry fields."""
    store = get_decision_telemetry_store()
    router = MultiLevelDecisionRouter(telemetry_store=store)
    task = CanonicalTaskState(
        task_id="t_telemetry_1",
        current_state="RUNNING",
        context_version=3,
    )

    # Execute a decision
    _, rec = router.select_next_action({"current_milestone": "COMPLETE"}, task_state=task)

    # Verify all 8 fields are populated and valid
    assert rec.task_id == "t_telemetry_1"
    assert rec.current_state == "RUNNING"
    assert rec.context_version == 3
    assert rec.model == "deterministic"
    assert rec.decision_type == DecisionType.NEXT_ACTION.value
    assert rec.confidence == 1.0
    assert rec.latency >= 0.0
    assert isinstance(rec.result, dict)
    assert rec.validate_telemetry() is True

    # Check that record is retrieved from store
    stored = store.get_latest_record(task_id="t_telemetry_1")
    assert stored is not None
    assert stored.task_id == "t_telemetry_1"


# =============================================================================
# 6. Sensitive Prompt & Log Sanitization
# =============================================================================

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

    # Safe log summary
    log_summary = safe_log_prompt(raw_prompt, max_chars=80)
    assert len(log_summary) <= 120
    assert "sk-" not in log_summary


# =============================================================================
# 7. Integration with ConversationTaskRouter
# =============================================================================

def test_conversation_task_router_multi_level_telemetry_integration():
    """ConversationTaskRouter records structured decision telemetry on every message."""
    store = get_decision_telemetry_store()
    task = CanonicalTaskState(
        task_id="t_conv_router_test",
        goal="Nellore to Bangalore bus",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which date should I search?",
        context_version=2,
    )
    mock_store = MagicMock()
    mock_store.get_active_canonical_task_for_session.return_value = task
    mock_store.get_canonical_tasks_for_conversation.return_value = [task]

    ctr = ConversationTaskRouter(task_store=mock_store)

    # 1. Deterministic Cancel (Level 0)
    d_cancel = ctr.route_message("cancel that task", session_id="s1")
    assert d_cancel.classification == RoutingClassification.CANCEL_TASK.value
    latest_rec = store.get_latest_record()
    assert latest_rec.level == DecisionLevel.LEVEL_0.value
    assert latest_rec.model == "deterministic"
    assert latest_rec.task_id == "t_conv_router_test"
    assert latest_rec.context_version == 2

    # 2. Laya Bounded Decision (Level 1)
    # When active task is RUNNING and user says "I prefer Bangalore Majestic instead"
    # (non-prefix modification), deterministic rules yield and Laya bounded classifier resolves it.
    task.status = TaskStateEnum.RUNNING.value
    task.pending_question = None
    d_mod = ctr.route_message("I prefer Bangalore Majestic instead", session_id="s1")
    assert d_mod.classification == RoutingClassification.MODIFY_ACTIVE_TASK.value
    latest_rec = store.get_latest_record()
    assert latest_rec.level == DecisionLevel.LEVEL_1.value
    assert latest_rec.model == "laya"
