"""Canonical Input Routing & Task Safeguard Tests.

Preserves behavioral routing safeguards (terminal-task non-attachment,
greeting/joke/new-task non-hijack, confirmation resolution, pause/resume/cancel,
and UnifiedInputPipeline session-scoped telemetry) on canonical interaction modules
after retirement of legacy ``core.conversation_task_router``.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from agents.main_agent import MainAgent, MainAgentContext
from contracts.agents.intent import IntentDecisionContract, IntentType
from contracts.agents.orchestration import OrchestrationResponse
from contracts.decision_routing import InteractionType
from contracts.task_state import CanonicalTaskState, TaskStateEnum
from core.slot_types import SlotType
from interaction.input_pipeline import UnifiedInputPipeline
from interaction.pending.pending_interaction import (
    PendingInteraction,
    PendingInteractionManager,
    QUESTION_TYPE_CONFIRMATION,
)
from interaction.routing.layer1_router import Layer1IntentRouter
from interaction.routing.pending_resolver import PendingInteractionResolver
from interaction.routing.task_ownership import OwnershipDecision, TaskOwnershipResolver
from persistence.task_state_store import TaskStateStore


def test_01_answer_pending_date_and_safeguard_non_hijack(tmp_path):
    """Pending DATE slot accepts valid date while greetings/jokes/new commands never attach to pending tasks."""
    store = TaskStateStore(db_path=str(tmp_path / "routing_safeguards.db"))
    task = CanonicalTaskState(
        task_id="task_bus_date_01",
        session_id="sess_1",
        goal="Search buses Nellore to Bangalore",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        pending_question="Which date should I search?",
    )
    store.save_canonical_task(task)
    pi = PendingInteraction(
        goal_id=task.goal,
        task_id="task_bus_date_01",
        session_id="sess_1",
        question="Which date should I search?",
        missing_slots=["date"],
        waiting_for="date",
        expected_input_types={"date": SlotType.DATE},
    )

    resolver = TaskOwnershipResolver()
    dec = resolver.resolve_ownership("October 10.", [pi], session_id="sess_1")
    assert dec.decision == OwnershipDecision.CONTINUE_TASK
    assert dec.target_task_id == "task_bus_date_01"

    new_dec = resolver.resolve_ownership("Open Spotify.", [pi], session_id="sess_1")
    assert new_dec.decision == OwnershipDecision.NEW_TASK

    l1 = Layer1IntentRouter()
    assert l1.classify("Hello!", session_id="sess_1").interaction_type == InteractionType.CHAT
    assert l1.classify("Tell me a joke", session_id="sess_1").interaction_type == InteractionType.CHAT


def test_02_terminal_tasks_never_selected_for_followup(tmp_path):
    """Completed and failed tasks are strictly excluded from follow-up task attachment."""
    pi_done = PendingInteraction(
        goal_id="done goal",
        task_id="task_done",
        session_id="sess_term",
        question="Date?",
        missing_slots=["date"],
    )
    pi_done.status = "COMPLETED"
    pi_done.current_state = "COMPLETED"
    pi_fail = PendingInteraction(
        goal_id="fail goal",
        task_id="task_fail",
        session_id="sess_term",
        question="Date?",
        missing_slots=["date"],
    )
    pi_fail.status = "FAILED"
    pi_fail.current_state = "FAILED"

    own = TaskOwnershipResolver().resolve_ownership("October 10.", [pi_done, pi_fail], session_id="sess_term")
    assert own.decision == OwnershipDecision.NO_MATCH
    assert own.target_task_id is None


def test_03_confirmation_yes_no_pause_resume_cancel():
    """MainAgent & PendingInteractionResolver handle confirmation yes/no and pause/resume/cancel cleanly."""
    pim = PendingInteractionManager()
    pi = PendingInteraction(
        goal_id="g_conf",
        task_id="t_conf",
        session_id="sess_conf",
        question="Send WhatsApp message?",
        question_type=QUESTION_TYPE_CONFIRMATION,
        missing_slots=["confirmation"],
        waiting_for="confirmation",
    )
    pim.register(pi)
    p_res = PendingInteractionResolver(pending_manager=pim)

    yes_dec = p_res.resolve("Yes", session_id="sess_conf")
    assert yes_dec is not None
    assert yes_dec.metadata.get("confirmation_resolved") == "CONFIRMED"

    no_dec = p_res.resolve("No", session_id="sess_conf")
    assert no_dec is not None
    assert no_dec.interaction_type == InteractionType.TASK_CONTROL
    assert no_dec.metadata.get("confirmation_resolved") == "REJECTED"

    agent = MainAgent()
    active = [{"task_id": "t_run", "action": "download file", "status": "RUNNING"}]
    assert (agent.classify_sync(MainAgentContext(user_text="Pause", active_tasks=active)).metadata or {}).get("control_action") == "PAUSE"
    assert (agent.classify_sync(MainAgentContext(user_text="Resume", active_tasks=active)).metadata or {}).get("control_action") == "RESUME"
    assert (agent.classify_sync(MainAgentContext(user_text="Cancel", active_tasks=active)).metadata or {}).get("control_action") == "CANCEL"


def test_04_unified_input_pipeline_session_routing_telemetry(tmp_path):
    """UnifiedInputPipeline records session-scoped routing decisions cleanly through MainAgent -> Orchestrator."""
    store = TaskStateStore(db_path=str(tmp_path / "uip_routing.db"))
    orchestrator = MagicMock()
    orchestrator.submit_task.return_value = OrchestrationResponse(
        task_id="task_uip_canon",
        status="RUNNING",
        accepted=True,
        plan_id="plan_1",
        message="Admitted",
    )
    main_agent = MagicMock()
    main_agent.classify_sync.return_value = IntentDecisionContract(
        intent_type=IntentType.ACTIONABLE_TASK,
        confidence=0.98,
        normalized_user_request="Open Spotify",
        original_text="Open Spotify",
        session_id="sess_uip",
        classification_reason="Deterministic action",
    )

    pipeline = UnifiedInputPipeline(orchestrator=orchestrator, main_agent=main_agent, task_store=store)
    req_id = pipeline.submit(source="TEXT", text="Open Spotify", metadata={"session_id": "sess_uip"})
    assert req_id.startswith("req_")
    rec = pipeline.get_last_routing_decision(session_id="sess_uip")
    assert rec is not None
    assert rec.session_id == "sess_uip"
    pipeline.clear_session_routing("sess_uip")
    assert pipeline.get_last_routing_decision(session_id="sess_uip") is None


def test_05_retired_router_safeguard_and_control_parity():
    """Preserves retired ConversationTaskRouter phrase & non-hijack safeguards on canonical routers."""
    ma = MainAgent()
    active_run = [{"task_id": "t_run_p5", "action": "Search flights", "status": "RUNNING"}]
    active_pause = [{"task_id": "t_pause_p5", "action": "Scrape pricing", "status": "PAUSED"}]
    active_wait = [{"task_id": "t_wait_p5", "action": "Book ticket", "status": "WAITING_FOR_USER"}]

    assert ma._classify_deterministic("hold on a minute", MainAgentContext(user_text="hold on a minute", active_tasks=active_run)).metadata["control_action"] == "PAUSE"
    assert ma._classify_deterministic("unpause", MainAgentContext(user_text="unpause", active_tasks=active_pause)).metadata["control_action"] == "RESUME"
    assert ma._classify_deterministic("cancel search", MainAgentContext(user_text="cancel search", active_tasks=active_run)).metadata["control_action"] == "CANCEL"
    assert ma._classify_deterministic("stop", MainAgentContext(user_text="stop", active_tasks=active_run)).metadata["control_action"] == "CANCEL"

    mod_dec = ma._classify_deterministic(
        "Actually use Bangalore Majestic.",
        MainAgentContext(user_text="Actually use Bangalore Majestic.", active_tasks=active_run),
    )
    assert mod_dec is not None and mod_dec.intent_type == IntentType.TASK_MODIFICATION

    greet_dec = ma._classify_deterministic("Hello, good morning!", MainAgentContext(user_text="Hello, good morning!", active_tasks=active_wait))
    joke_dec = ma._classify_deterministic("Tell me a joke", MainAgentContext(user_text="Tell me a joke", active_tasks=active_wait))
    new_dec = ma._classify_deterministic(
        "Play Bohemian Rhapsody on Spotify",
        MainAgentContext(user_text="Play Bohemian Rhapsody on Spotify", active_tasks=active_wait),
    )
    assert greet_dec.intent_type == IntentType.CHAT and greet_dec.target_task_id is None
    assert joke_dec.intent_type == IntentType.CHAT and joke_dec.target_task_id is None
    assert new_dec.intent_type == IntentType.ACTIONABLE_TASK and new_dec.target_task_id is None

    pi = PendingInteraction(
        goal_id="Book ticket",
        task_id="t_wait_p5",
        session_id="sess_p5",
        question="Which date should I search?",
        missing_slots=["date"],
        waiting_for="date",
        expected_input_types={"date": SlotType.DATE},
    )
    own = TaskOwnershipResolver()
    assert own.resolve_ownership("Hello, good morning!", [pi], session_id="sess_p5").decision == OwnershipDecision.NO_MATCH
    assert own.resolve_ownership("Tell me a joke", [pi], session_id="sess_p5").decision == OwnershipDecision.NO_MATCH
    assert own.resolve_ownership("Play Bohemian Rhapsody on Spotify", [pi], session_id="sess_p5").decision == OwnershipDecision.NEW_TASK
    assert own.resolve_ownership("October 10.", [pi], session_id="sess_p5").decision == OwnershipDecision.CONTINUE_TASK
    assert own.resolve_ownership("Nellore", [pi], session_id="sess_p5").decision == OwnershipDecision.NO_MATCH
    no_cand = own.resolve_ownership("Nellore", [], session_id="sess_p5")
    assert no_cand.target_task_id is None
