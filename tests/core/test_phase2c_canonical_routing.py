"""
Phase 2C Validation Suite: Canonical Routing Convergence + Task Boundary Enforcement.
tests/core/test_phase2c_canonical_routing.py

Tests:
1. Canonical classification: CHAT -> conversational path
2. Canonical classification: TASK -> task path
3. Canonical classification: TASK_CONTROL -> control path
4. Canonical classification: CLARIFICATION -> pending interaction path
5. Canonical classification: IGNORE -> cheap discard
6. No duplicate classification: CHAT never overridden to TASK by ConversationTaskRouter
7. No duplicate classification: TASK never downgraded to CONVERSATION by ConversationTaskRouter
8. CHAT isolation: TaskScheduler not called on CHAT
9. CHAT isolation: AgentHarness not called on CHAT
10. CHAT isolation: Browser & WhatsApp automation not called on CHAT
11. TASK preservation: TASK requests reach task pipeline / TaskScheduler
12. TASK_CONTROL: cancellation uses existing cancellation mechanisms
13. CLARIFICATION: pending interaction remains associated with session_id, turn_id
14. Active task + CHAT: active_task_id does NOT force subsequent speech into TASK
15. Identity: decision.session_id and turn_id remain intact through routing
16. Context integration: CHAT reaches ContextManager, TASK does not invoke CHAT context
17. Task follow-up: task modification / follow-up reaches task pipeline
18. Observability: routing boundary emits structured events with safe metadata
"""

import time
from typing import Optional, Dict, Any
import pytest
from unittest.mock import MagicMock, patch

from core.session.context import SessionContext, TurnContext
from core.session.manager import get_session_manager, reset_session_manager
from core.interaction.types import InteractionType, InteractionDecision
from core.interaction.router import get_layer1_intent_router, reset_layer1_intent_router
from core.context.manager import get_context_manager, reset_context_manager
from core.unified_input_pipeline import UnifiedInputPipeline
from core.conversation_task_router import (
    get_conversation_task_router,
    RoutingClassification,
    ConversationRoutingDecision,
)
from core.pending_interaction import get_pending_interaction_manager, PendingInteraction


def _make_decision(
    interaction_type: InteractionType,
    text: str,
    session_id: str = "sess_c",
    turn_id: str = "turn_c",
    confidence: float = 0.95,
    reason: str = "test",
    active_task_id: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> InteractionDecision:
    return InteractionDecision(
        interaction_type=interaction_type,
        confidence=confidence,
        normalized_text=text.lower().rstrip("?!.").strip(),
        original_text=text,
        reason=reason,
        session_id=session_id,
        turn_id=turn_id,
        active_task_id=active_task_id,
        metadata=metadata or {},
    )


@pytest.fixture(autouse=True)
def clean_singletons():
    """Ensure clean singletons between tests."""
    reset_session_manager()
    reset_layer1_intent_router()
    reset_context_manager()
    yield
    reset_session_manager()
    reset_layer1_intent_router()
    reset_context_manager()


class TestPhase2CCanonicalRouting:

    # -----------------------------------------------------------------------
    # 1. Canonical Classification Routes
    # -----------------------------------------------------------------------

    def test_01_canonical_chat_routing_conversational_path(self):
        """1. CHAT interaction follows conversational fast-path without task scheduler."""
        pipeline = UnifiedInputPipeline()
        sm = get_session_manager()
        sess = sm.create_session("sess_chat_01")
        turn = sess.create_turn("What is a deadlock?")

        with patch("providers.llm.gateway.generate_chat", return_value={"text": "A deadlock is a condition in OS."}) as mock_llm:
            with patch("core.task_scheduler.TaskScheduler.create_task") as mock_sched:
                with patch("services.voice.speak.speak") as mock_speak:
                    req_id = pipeline.submit(
                        source="VOICE",
                        text="What is a deadlock?",
                        metadata={
                            "session_id": sess.session_id,
                            "turn_id": turn.turn_id,
                        }
                    )
                    assert req_id.startswith("req_")
                    mock_llm.assert_called_once()
                    mock_sched.assert_not_called()
                    mock_speak.assert_called_once_with("A deadlock is a condition in OS.")

    def test_02_canonical_task_routing_task_path(self):
        """2. TASK interaction reaches task pipeline."""
        pipeline = UnifiedInputPipeline()
        sm = get_session_manager()
        sess = sm.create_session("sess_task_02")
        turn = sess.create_turn("Open Chrome")

        with patch("core.orchestrator.Orchestrator.process_turn") as mock_orch:
            from core.orchestrator import OrchestrationDecision, OrchestrationDecisionType
            mock_orch.return_value = OrchestrationDecision(
                decision_type=OrchestrationDecisionType.NEW_TASK,
                command="open chrome",
                request_id="req_test",
            )
            req_id = pipeline.submit(
                source="VOICE",
                text="Open Chrome",
                metadata={
                    "session_id": sess.session_id,
                    "turn_id": turn.turn_id,
                }
            )
            assert req_id.startswith("req_")
            mock_orch.assert_called_once()

    def test_03_canonical_task_control_routing(self):
        """3. TASK_CONTROL interaction halts execution without task scheduling."""
        pipeline = UnifiedInputPipeline()
        sm = get_session_manager()
        sess = sm.create_session("sess_ctrl_03")
        turn = sess.create_turn("Cancel that.")

        with patch("services.voice.speak.interrupt_speech") as mock_interrupt:
            with patch("core.task_scheduler.TaskScheduler.create_task") as mock_sched:
                with patch("core.orchestrator.Orchestrator.process_turn") as mock_orch:
                    req_id = pipeline.submit(
                        source="VOICE",
                        text="Cancel that.",
                        metadata={
                            "session_id": sess.session_id,
                            "turn_id": turn.turn_id,
                        }
                    )
                    assert req_id.startswith("req_")
                    mock_interrupt.assert_called_once()
                    mock_sched.assert_not_called()
                    mock_orch.assert_not_called()

    def test_04_canonical_clarification_routing(self):
        """4. CLARIFICATION interaction routes to pending interaction resolver."""
        sm = get_session_manager()
        sess = sm.create_session("sess_clar_04")
        sess.pending_interaction = {
            "type": "contact_disambiguation",
            "task_id": "task_msg_01",
            "question": "Which Suhas?",
        }
        turn = sess.create_turn("The one from college.")

        pipeline = UnifiedInputPipeline()
        with patch("core.orchestrator.Orchestrator.process_turn") as mock_orch:
            from core.orchestrator import OrchestrationDecision, OrchestrationDecisionType
            mock_orch.return_value = OrchestrationDecision(
                decision_type=OrchestrationDecisionType.CONTINUE_TASK,
                command="The one from college.",
                target_task_id="task_msg_01",
            )
            req_id = pipeline.submit(
                source="VOICE",
                text="The one from college.",
                metadata={
                    "session_id": sess.session_id,
                    "turn_id": turn.turn_id,
                    "pending_interaction": sess.pending_interaction,
                }
            )
            assert req_id.startswith("req_")
            mock_orch.assert_called_once()

    def test_05_canonical_ignore_routing_cheap_discard(self):
        """5. IGNORE terminates cheaply without invoking LLM, scheduler, or context manager."""
        pipeline = UnifiedInputPipeline()
        with patch("providers.llm.gateway.generate_chat") as mock_llm:
            with patch("core.task_scheduler.TaskScheduler.create_task") as mock_sched:
                with patch("core.context.manager.ContextManager.build") as mock_cm:
                    req_id = pipeline.submit(source="VOICE", text="[noise]")
                    mock_llm.assert_not_called()
                    mock_sched.assert_not_called()
                    mock_cm.assert_not_called()

    # -----------------------------------------------------------------------
    # 2. No Duplicate Classification
    # -----------------------------------------------------------------------

    def test_06_no_duplicate_classification_chat_never_overridden_to_task(self):
        """6. Canonical CHAT is NEVER overridden to TASK by ConversationTaskRouter."""
        ctr = get_conversation_task_router()
        decision = ctr.route_message(
            text="Explain Raft.",
            metadata={"interaction_type": "CHAT"}
        )
        assert decision.classification == RoutingClassification.CONVERSATION.value
        assert decision.decision == RoutingClassification.CONVERSATION.value
        assert decision.task_id is None

    def test_07_no_duplicate_classification_task_never_downgraded_to_conversation(self):
        """7. Canonical TASK is NEVER downgraded to CONVERSATION by ConversationTaskRouter."""
        ctr = get_conversation_task_router()
        # Even if text has pleasantries, canonical TASK ensures it is not classified as CONVERSATION
        decision = ctr.route_message(
            text="Hello Sam, please open Spotify and play music",
            metadata={"interaction_type": "TASK"}
        )
        assert decision.classification != RoutingClassification.CONVERSATION.value
        assert decision.decision != RoutingClassification.CONVERSATION.value

    # -----------------------------------------------------------------------
    # 3. CHAT Isolation
    # -----------------------------------------------------------------------

    def test_08_chat_isolation_task_scheduler_not_called(self):
        """8. TaskScheduler.create_task is strictly NOT called for CHAT."""
        pipeline = UnifiedInputPipeline()
        with patch("providers.llm.gateway.generate_chat", return_value={"text": "Raft is a consensus algorithm."}):
            with patch("core.task_scheduler.TaskScheduler.create_task") as mock_create_task:
                pipeline.submit(source="VOICE", text="Explain Raft consensus.")
                mock_create_task.assert_not_called()

    def test_09_chat_isolation_agent_harness_not_called(self):
        """9. AgentHarness is strictly NOT called for CHAT."""
        pipeline = UnifiedInputPipeline()
        with patch("providers.llm.gateway.generate_chat", return_value={"text": "Asyncio is asynchronous I/O."}):
            with patch("core.agent_harness.AgentHarness") as mock_harness:
                pipeline.submit(source="VOICE", text="How does asyncio work?")
                mock_harness.assert_not_called()

    def test_10_chat_isolation_browser_and_whatsapp_not_called(self):
        """10. ActionExecutor / Automation drivers are strictly NOT called for CHAT."""
        pipeline = UnifiedInputPipeline()
        with patch("providers.llm.gateway.generate_chat", return_value={"text": "Why did the chicken cross the road?"}):
            with patch("services.action_executor.ActionExecutor") as mock_executor:
                pipeline.submit(source="VOICE", text="Tell me a joke.")
                mock_executor.assert_not_called()

    # -----------------------------------------------------------------------
    # 4. TASK Preservation
    # -----------------------------------------------------------------------

    def test_11_task_preservation_reaches_task_pipeline(self):
        """11. TASK commands still reach the task execution pipeline."""
        pipeline = UnifiedInputPipeline()
        with patch("core.orchestrator.Orchestrator.process_turn") as mock_orch:
            from core.orchestrator import OrchestrationDecision, OrchestrationDecisionType
            mock_orch.return_value = OrchestrationDecision(
                decision_type=OrchestrationDecisionType.NEW_TASK,
                command="open spotify",
                request_id="req_spotify",
            )
            pipeline.submit(source="VOICE", text="Open Spotify")
            mock_orch.assert_called_once()
            call_kwargs = mock_orch.call_args[1]
            assert "open spotify" in call_kwargs["text"].lower()

    # -----------------------------------------------------------------------
    # 5. TASK_CONTROL Cancellation
    # -----------------------------------------------------------------------

    def test_12_task_control_uses_existing_cancellation(self):
        """12. TASK_CONTROL uses existing cancellation and speech interruption."""
        pim = get_pending_interaction_manager()
        pending = PendingInteraction(
            goal_id="goal_test_99",
            task_id="task_test_99",
            request_id="req_test_99",
            question="Which contact?",
            session_id="sess_ctrl_test",
        )
        pim.register(pending)
        assert pim.get_active(session_id="sess_ctrl_test") is not None

        pipeline = UnifiedInputPipeline()
        with patch("services.voice.speak.interrupt_speech") as mock_interrupt:
            pipeline.submit(
                source="VOICE",
                text="Stop.",
                metadata={"session_id": "sess_ctrl_test"}
            )
            mock_interrupt.assert_called_once()
            # Pending interaction was cancelled
            assert pim.get_active(session_id="sess_ctrl_test") is None

    # -----------------------------------------------------------------------
    # 6. CLARIFICATION Association
    # -----------------------------------------------------------------------

    def test_13_clarification_preserves_session_and_turn_identity(self):
        """13. Clarification retains session_id and turn_id through routing."""
        sm = get_session_manager()
        sess = sm.create_session("sess_identity_preserve")
        sess.pending_interaction = {"question": "Which Suhas?"}
        turn = sess.create_turn("The one from college.")

        pipeline = UnifiedInputPipeline()
        with patch("core.orchestrator.Orchestrator.process_turn") as mock_orch:
            from core.orchestrator import OrchestrationDecision, OrchestrationDecisionType
            mock_orch.return_value = OrchestrationDecision(
                decision_type=OrchestrationDecisionType.CONTINUE_TASK,
                command="The one from college.",
            )
            pipeline.submit(
                source="VOICE",
                text="The one from college.",
                metadata={
                    "session_id": sess.session_id,
                    "turn_id": turn.turn_id,
                    "pending_interaction": sess.pending_interaction,
                }
            )
            call_meta = mock_orch.call_args[1]["metadata"]
            assert call_meta["session_id"] == "sess_identity_preserve"
            assert call_meta["turn_id"] == turn.turn_id

    # -----------------------------------------------------------------------
    # 7. Active Task + Conversation (Invariant 11)
    # -----------------------------------------------------------------------

    def test_14_active_task_with_chat_query_remains_chat(self):
        """14. Having active_task_id does NOT force subsequent speech into TASK."""
        sm = get_session_manager()
        sess = sm.create_session("sess_active_task_chat")
        sess.active_task_id = "task_running_in_bg_123"

        pipeline = UnifiedInputPipeline()
        with patch("providers.llm.gateway.generate_chat", return_value={"text": "A deadlock occurs when processes wait on each other."}) as mock_llm:
            with patch("core.task_scheduler.TaskScheduler.create_task") as mock_sched:
                pipeline.submit(
                    source="VOICE",
                    text="While that's running, explain what a deadlock is.",
                    metadata={"session_id": sess.session_id}
                )
                # Must go to conversational reasoning, NOT task scheduling
                mock_llm.assert_called_once()
                mock_sched.assert_not_called()

    # -----------------------------------------------------------------------
    # 8. Identity Propagation
    # -----------------------------------------------------------------------

    def test_15_identity_propagation_through_routing_boundary(self):
        """15. session_id and turn_id remain intact through canonical routing."""
        sm = get_session_manager()
        sess = sm.create_session("sess_prop_exact_888")
        turn = sess.create_turn("Good morning Sam.")

        pipeline = UnifiedInputPipeline()
        with patch("providers.llm.gateway.generate_chat", return_value={"text": "Good morning!"}):
            with patch("core.unified_input_pipeline.emit_event") as mock_emit:
                pipeline.submit(
                    source="VOICE",
                    text="Good morning Sam.",
                    metadata={
                        "session_id": sess.session_id,
                        "turn_id": turn.turn_id,
                    }
                )
                # Check INTERACTION_ROUTED event payload
                routed_events = [c for c in mock_emit.call_args_list if c[0][0] == "INTERACTION_ROUTED"]
                assert len(routed_events) == 1
                payload = routed_events[0][0][1]
                assert payload["session_id"] == "sess_prop_exact_888"
                assert payload["turn_id"] == turn.turn_id
                assert payload["interaction_type"] == "CHAT"

    # -----------------------------------------------------------------------
    # 9. Context Integration
    # -----------------------------------------------------------------------

    def test_16_context_manager_integration_on_chat(self):
        """16. CHAT reaches ContextManager.build, and TASK does not invoke CHAT context."""
        cm = get_context_manager()
        initial_count = cm.assembly_count

        pipeline = UnifiedInputPipeline()
        # 1. CHAT invocation -> increments assembly count
        with patch("providers.llm.gateway.generate_chat", return_value={"text": "Hi!"}):
            pipeline.submit(source="VOICE", text="Hello Buddy")
            assert cm.assembly_count == initial_count + 1

        # 2. TASK invocation -> does NOT invoke ContextManager for CHAT
        with patch("core.orchestrator.Orchestrator.process_turn") as mock_orch:
            from core.orchestrator import OrchestrationDecision, OrchestrationDecisionType
            mock_orch.return_value = OrchestrationDecision(
                decision_type=OrchestrationDecisionType.NEW_TASK,
                command="open notepad",
            )
            pipeline.submit(source="VOICE", text="Open Notepad")
            assert cm.assembly_count == initial_count + 1

    # -----------------------------------------------------------------------
    # 10. Task Follow-Up
    # -----------------------------------------------------------------------

    def test_17_task_followup_modification_preserves_task_context(self):
        """17. Task modification follow-up preserves task context and reaches task pipeline."""
        sm = get_session_manager()
        sess = sm.create_session("sess_followup")
        sess.active_task_id = "task_browser_55"

        pipeline = UnifiedInputPipeline()
        with patch("core.orchestrator.Orchestrator.process_turn") as mock_orch:
            from core.orchestrator import OrchestrationDecision, OrchestrationDecisionType
            mock_orch.return_value = OrchestrationDecision(
                decision_type=OrchestrationDecisionType.CONTINUE_TASK,
                command="Actually search for Docker instead.",
                target_task_id="task_browser_55",
            )
            pipeline.submit(
                source="VOICE",
                text="Actually search for Docker instead.",
                metadata={"session_id": sess.session_id, "active_task_id": "task_browser_55"}
            )
            mock_orch.assert_called_once()
            call_meta = mock_orch.call_args[1]["metadata"]
            assert call_meta["active_task_id"] == "task_browser_55"
            assert call_meta["interaction_type"] == "TASK"

    # -----------------------------------------------------------------------
    # 11. Observability
    # -----------------------------------------------------------------------

    def test_18_observability_events_emitted_with_safe_metadata(self):
        """18. Structured routing events are emitted with safe metadata (no API keys, no full sensitive prompts)."""
        pipeline = UnifiedInputPipeline()
        with patch("providers.llm.gateway.generate_chat", return_value={"text": "TCP is a reliable protocol."}):
            with patch("core.unified_input_pipeline.emit_event") as mock_emit:
                pipeline.submit(source="VOICE", text="Tell me how TCP works.")
                emitted_names = [c[0][0] for c in mock_emit.call_args_list]
                assert "INTERACTION_ROUTED" in emitted_names
                assert "CHAT_REASONING_STARTED" in emitted_names
                assert "CHAT_REASONING_COMPLETED" in emitted_names

                for call in mock_emit.call_args_list:
                    event_data = call[0][1]
                    assert "api_key" not in event_data
                    assert "token" not in event_data
                    assert "password" not in event_data
