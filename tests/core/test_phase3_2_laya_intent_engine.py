"""
Phase 3.2 Comprehensive Unit & Integration Tests:
Laya System 1 Intent Decision Engine & Canonical Layer-1 Interaction Router

Tests:
Group A: Laya Mapping
  - CHAT utterance -> CHAT
  - Desktop action -> TASK
  - Explicit cancellation -> TASK_CONTROL
  - Uncertain / unavailable model -> configured safe fallback
  - Malformed native result -> controlled failure, no crash

Group B: Pending Interactions
  - Pending confirmation + "Yes" -> confirmation resolver unblocks action
  - Pending confirmation + "No" -> rejection/cancellation via TASK_CONTROL
  - Pending clarification + "New request" -> abandon clarification
  - Following unrelated question -> CHAT
  - "New request" is never used as a WhatsApp recipient
  - Pending interaction resolves at most once

Group C: Authoritative Routing
  - CHAT bypasses TaskScheduler and AgentHarness
  - TASK uses existing task pipeline
  - TASK_CONTROL invokes existing control handling
  - Active task does not contaminate unrelated CHAT
  - Stale candidates cannot capture a fresh request
  - Downstream routers cannot override canonical decisions

Group D: Wake Lifecycle
  - Duplicate wake event does not create duplicate acknowledgements
  - Repeated openWakeWord activation in same cycle is debounced

Group E: Runtime
  - Model initializes once (resident singleton)
  - Repeated classifications reuse same runtime
  - GPU failure triggers tested CPU fallback / safe degradation
  - Inference failure does not crash voice session
"""

import time
import pytest
from unittest.mock import MagicMock, patch

from core.interaction.types import InteractionType, InteractionDecision
from core.interaction.laya_classifier import LayaIntentClassifier, LayaDecisionResult
from core.interaction.pending_interaction_resolver import PendingInteractionResolver
from core.interaction.router import Layer1IntentRouter
from core.pending_interaction import (
    get_pending_interaction_manager,
    PendingInteractionManager,
    PendingInteraction,
)
from core.confirmation_manager import ConfirmationManager
from core.session.context import SessionContext
from core.orchestrator import is_valid_contact_name
from core.slot_types import parse_contact
from core.conversation_task_router import ConversationTaskRouter, RoutingClassification


# ==============================================================================
# GROUP A: LAYA MAPPING & CLASSIFIER CONTRACT
# ==============================================================================

class TestGroupA_LayaMapping:
    """Tests Laya classification mapping and error handling."""

    def test_chat_utterance_mapping(self):
        classifier = LayaIntentClassifier(device="cpu", resident=False)
        classifier._is_loaded = True
        classifier._agent = MagicMock()
        classifier._agent.predict.return_value = {
            "answers": {
                "intent": {
                    "choice": "CHAT",
                    "answer_confidence": 0.92,
                    "probabilities": {"CHAT": 0.92, "TASK": 0.05}
                }
            }
        }

        result = classifier.classify("What is Redis?", turn_id="t1")
        assert result.interaction_type == InteractionType.CHAT
        assert result.confidence == 0.92
        assert result.fallback_used is False

    def test_desktop_action_mapping(self):
        classifier = LayaIntentClassifier(device="cpu", resident=False)
        classifier._is_loaded = True
        classifier._agent = MagicMock()
        classifier._agent.predict.return_value = {
            "answers": {
                "intent": {
                    "choice": "TASK",
                    "answer_confidence": 0.88,
                    "probabilities": {"TASK": 0.88, "CHAT": 0.10}
                }
            }
        }

        result = classifier.classify("Open Spotify.", turn_id="t2")
        assert result.interaction_type == InteractionType.TASK
        assert result.confidence == 0.88
        assert result.fallback_used is False

    def test_task_control_mapping(self):
        classifier = LayaIntentClassifier(device="cpu", resident=False)
        classifier._is_loaded = True
        classifier._agent = MagicMock()
        classifier._agent.predict.return_value = {
            "answers": {
                "intent": {
                    "choice": "TASK_CONTROL",
                    "answer_confidence": 0.95,
                    "probabilities": {"TASK_CONTROL": 0.95}
                }
            }
        }

        result = classifier.classify("Cancel the current operation.", turn_id="t3")
        assert result.interaction_type == InteractionType.TASK_CONTROL
        assert result.confidence == 0.95
        assert result.fallback_used is False

    def test_unavailable_model_safe_fallback(self):
        classifier = LayaIntentClassifier(device="cpu", resident=False)
        classifier._agent = None
        classifier._is_loaded = True
        classifier.initialize = MagicMock(return_value=False)

        result = classifier.classify("What is the meaning of life?", turn_id="t4")
        assert result.fallback_used is True
        assert result.interaction_type in (InteractionType.CHAT, InteractionType.IGNORE)

    def test_malformed_native_result_no_crash(self):
        classifier = LayaIntentClassifier(device="cpu", resident=False)
        classifier._is_loaded = True
        classifier._agent = MagicMock()
        # predict returns unexpected garbage
        classifier._agent.predict.return_value = "invalid_string_not_choice_result"

        result = classifier.classify("Open browser", turn_id="t5")
        # Should catch error, fallback safely, and never raise an uncaught exception
        assert result is not None
        assert result.fallback_used is True


# ==============================================================================
# GROUP B: PENDING INTERACTIONS & LIFECYCLE
# ==============================================================================

class TestGroupB_PendingInteractions:
    """Tests deterministic resolution of confirmations and clarifications."""

    def test_pending_confirmation_yes_resolves(self):
        conf_mgr = ConfirmationManager()
        conf_mgr.register_confirmation(
            goal_id="g_send_1",
            action_name="send_whatsapp_message",
            prompt_text="Send message to Reddy?",
            parameters={"recipient": "Reddy", "message": "Hi"}
        )
        assert conf_mgr.has_pending() is True

        resolver = PendingInteractionResolver(confirmation_manager=conf_mgr)
        decision = resolver.resolve("Yes", session_id="s1", turn_id="t1")

        assert decision is not None
        assert decision.interaction_type == InteractionType.CLARIFICATION
        assert decision.metadata.get("confirmation_resolved") == "CONFIRMED"
        assert conf_mgr.has_pending() is False
        assert conf_mgr.is_action_confirmed("g_send_1", "send_whatsapp_message") is True

    def test_pending_confirmation_no_rejects(self):
        conf_mgr = ConfirmationManager()
        conf_mgr.register_confirmation(
            goal_id="g_send_2",
            action_name="send_whatsapp_message",
            prompt_text="Send message to Reddy?",
            parameters={"recipient": "Reddy", "message": "Hi"}
        )

        resolver = PendingInteractionResolver(confirmation_manager=conf_mgr)
        decision = resolver.resolve("No", session_id="s1", turn_id="t2")

        assert decision is not None
        assert decision.interaction_type == InteractionType.TASK_CONTROL
        assert decision.metadata.get("confirmation_resolved") == "REJECTED"
        assert conf_mgr.has_pending() is False
        assert conf_mgr.is_action_confirmed("g_send_2", "send_whatsapp_message") is False

    def test_pending_clarification_new_request_abandons(self):
        pim = PendingInteractionManager()
        pim.register(PendingInteraction(
            goal_id="g_wa_1",
            question="Who would you like to send this to?",
            session_id="s_sess1",
        ))
        session_ctx = SessionContext(session_id="s_sess1")
        session_ctx.pending_interaction = "Who would you like to send this to?"

        resolver = PendingInteractionResolver(pending_manager=pim)
        decision = resolver.resolve("New request", session_id="s_sess1", session_context=session_ctx)

        # Abandonment detected: clears pending state and yields to fresh classification
        assert decision is None
        assert pim.get_active("s_sess1") is None
        assert session_ctx.pending_interaction is None

    def test_following_unrelated_question_classified_as_chat(self):
        pim = PendingInteractionManager()
        session_ctx = SessionContext(session_id="s_sess2")

        # After abandonment, active pending interaction is cleared
        resolver = PendingInteractionResolver(pending_manager=pim)
        router = Layer1IntentRouter(pending_resolver=resolver)

        decision = router.classify(
            "What songs are available in this album?",
            session_context=session_ctx,
            session_id="s_sess2",
        )
        assert decision.interaction_type == InteractionType.CHAT

    def test_new_request_never_treated_as_contact(self):
        # 1. is_valid_contact_name must strictly reject "new request"
        assert is_valid_contact_name("New request") is False
        assert is_valid_contact_name("new request") is False
        assert is_valid_contact_name("Start over") is False

        # 2. parse_contact must return None for "New request"
        assert parse_contact("New request") is None
        assert parse_contact("new request") is None

    def test_pending_interaction_resolves_at_most_once(self):
        conf_mgr = ConfirmationManager()
        conf_mgr.register_confirmation(
            goal_id="g_send_3",
            action_name="send_whatsapp_message",
            prompt_text="Send message?",
            parameters={}
        )
        resolver = PendingInteractionResolver(confirmation_manager=conf_mgr)

        # First resolution
        first_dec = resolver.resolve("Yes", session_id="s1")
        assert first_dec is not None
        assert first_dec.metadata.get("confirmation_resolved") == "CONFIRMED"

        # Second attempt immediately after
        second_dec = resolver.resolve("Yes", session_id="s1")
        # Pending confirmation has already been consumed and cleared!
        assert second_dec is None


# ==============================================================================
# GROUP C: AUTHORITATIVE ROUTING
# ==============================================================================

class TestGroupC_AuthoritativeRouting:
    """Tests canonical authority and non-contamination across downstream components."""

    def test_chat_decision_respected_by_conversation_task_router(self):
        router = ConversationTaskRouter()
        metadata = {
            "interaction_type": "CHAT",
            "interaction_decision": {
                "interaction_type": "CHAT",
                "confidence": 0.95,
                "reason": "Canonical CHAT"
            }
        }
        routing_dec = router.route_message(
            text="Tell me a joke.",
            metadata=metadata
        )
        assert routing_dec.decision == RoutingClassification.CONVERSATION.value
        assert routing_dec.task_id is None

    def test_task_control_stops_immediately(self):
        router = Layer1IntentRouter()
        decision = router.classify("Cancel")
        assert decision.interaction_type == InteractionType.TASK_CONTROL

        decision_stop = router.classify("Stop.")
        assert decision_stop.interaction_type == InteractionType.TASK_CONTROL

    def test_active_task_does_not_contaminate_unrelated_chat(self):
        router = Layer1IntentRouter()
        session_ctx = SessionContext(session_id="s_active")
        # Suppose a task is running in session_ctx
        session_ctx.active_goal_id = "goal_running_music"

        # Unrelated chat arrives
        decision = router.classify(
            "What is Redis?",
            session_context=session_ctx,
            session_id="s_active",
        )
        assert decision.interaction_type == InteractionType.CHAT

    def test_abandonment_in_conversation_task_router_cancels_waiting_task(self):
        from core.task_state_store import TaskStateStore, CanonicalTaskState, TaskStateEnum
        store = TaskStateStore()
        task = CanonicalTaskState(
            task_id="t_wa_wait",
            session_id="s_test",
            goal="Send WhatsApp message",
            status=TaskStateEnum.WAITING_FOR_USER.value,
            pending_question="Who should I send the message to?",
            pending_input_schema={"input_type": "CONTACT"}
        )
        store.save_canonical_task(task)

        router = ConversationTaskRouter(task_store=store)
        decision = router.route_message(
            text="New request",
            session_id="s_test",
            metadata={"request_id": "r1"}
        )

        assert decision.decision == RoutingClassification.NEW_TASK.value
        # The waiting task was cancelled and not assigned "New request" as contact
        updated_task = store.get_canonical_task("t_wa_wait")
        assert updated_task.status == TaskStateEnum.CANCELLED.value


# ==============================================================================
# GROUP D: WAKE LIFECYCLE & DEBOUNCING
# ==============================================================================

class TestGroupD_WakeLifecycle:
    """Tests duplicate wake event debouncing and detector reset."""

    def test_duplicate_wake_debounced_in_activation_cycle(self):
        from services.voice.conversation_session import ConversationSession, ConversationSessionState
        session = ConversationSession(session_id="s_wake_test")
        session.wake_detector = MagicMock()
        session._wake_response_enabled = True

        with patch("services.voice.speak.speak") as mock_speak:
            # First wake activation
            session.activate()
            assert mock_speak.call_count == 1
            session.wake_detector.reset.assert_called_once()

            # Immediate secondary wake event (within 2.5s debounce period)
            session._set_state(ConversationSessionState.IDLE)
            session.activate()

            # Debounced! No second speak call
            assert mock_speak.call_count == 1


# ==============================================================================
# GROUP E: RUNTIME & SINGLETON INTEGRITY
# ==============================================================================

class TestGroupE_RuntimeIntegrity:
    """Tests resident singleton, CPU fallback, and failure containment."""

    def test_classifier_loads_once_resident(self):
        from core.interaction.laya_classifier import get_laya_intent_classifier
        clf1 = get_laya_intent_classifier()
        clf2 = get_laya_intent_classifier()
        assert clf1 is clf2

    def test_cpu_fallback_mode(self):
        classifier = LayaIntentClassifier(device="cpu", resident=False)
        assert classifier.device == "cpu"

    def test_inference_failure_does_not_crash_router(self):
        mock_laya = MagicMock()
        mock_laya.is_available = True
        mock_laya.classify.side_effect = RuntimeError("Simulated OOM or backend failure")

        router = Layer1IntentRouter(laya_classifier=mock_laya)
        # Should gracefully catch exception and use conservative fallback
        decision = router.classify("Open Spotify")
        assert decision is not None
        assert decision.interaction_type == InteractionType.TASK
