"""
Unified Input Ingestion Pipeline for Sam.

Provides a single canonical entry point for all user interactions (voice, text UI, WebSocket).
Guarantees sub-10ms command acceptance, instant request ID generation, and immediate task enqueueing
without blocking for reasoning, network, or desktop execution.
"""

import time
import uuid
import threading
from typing import Optional, Dict, Any

from logs.logger import logger
from core.events import emit_event
from core.task_scheduler import get_task_scheduler, Task
from core.runtime_mode import RuntimeMode, get_runtime_mode


class UnifiedInputPipeline:
    """
    Unified Ingestor for voice transcripts and UI text commands.
    """

    def __init__(self):
        self._scheduler = get_task_scheduler()
        self._active_requests: Dict[str, str] = {}
        self._completed_requests: Dict[str, str] = {}
        self._request_guard_lock = threading.Lock()
        self._last_routing_decision: Optional[Any] = None

    def _complete_request(self, req_id: str, clean_text: str) -> None:
        with self._request_guard_lock:
            self._active_requests.pop(req_id, None)
            self._completed_requests[req_id] = clean_text
            if len(self._completed_requests) > 1000:
                oldest_k = next(iter(self._completed_requests))
                self._completed_requests.pop(oldest_k, None)

    def submit(
        self,
        source: str,
        text: str,
        metadata: Optional[Dict[str, Any]] = None
    ) -> str:
        """
        Ingests user input immediately, generates a request_id, enqueues the task,
        and returns the request_id without blocking.

        Args:
            source: 'VOICE' or 'TEXT' (or 'SYSTEM' / 'PROACTIVE')
            text: Transcribed or typed user command
            metadata: Optional metadata dictionary

        Returns:
            request_id (str)
        """
        t0 = time.time()
        clean_text = text.strip() if text else ""
        meta_dict = dict(metadata or {})
        req_id = meta_dict.get("request_id") or f"req_{uuid.uuid4().hex[:8]}"
        norm_source = source.upper().strip()

        with self._request_guard_lock:
            if req_id in self._active_requests or (req_id in self._completed_requests and not meta_dict.get("is_retry")):
                logger.warning(f"[UnifiedInputPipeline] Duplicate request_id='{req_id}' already active/completed. Rejecting duplicate ingestion.")
                return req_id
            self._active_requests[req_id] = clean_text

        logger.info(f"[REQUEST] User: {clean_text}")
        logger.debug(
            f"[INPUT]\n"
            f"request_id={req_id}\n"
            f"source={norm_source}\n"
            f"text=\"{clean_text}\""
        )

        if not clean_text:
            logger.warning(f"[UnifiedInputPipeline] Received empty input from source={norm_source}. Discarding.")
            self._complete_request(req_id, clean_text)
            return req_id

        try:
            from core.user_event_stream import emit_user_event
            emit_user_event("USER_MESSAGE", clean_text, {"source": norm_source, "request_id": req_id})
        except Exception:
            pass

        try:
            from core.proactive_engine import _engine
            if _engine:
                _engine.has_user_interacted = True
        except Exception:
            pass

        # Phase 2: Authoritative Conversation Task Routing
        from core.conversation_task_router import get_conversation_task_router
        session_id = meta_dict.get("session_id", "default_session")
        conversation_id = meta_dict.get("conversation_id", "default_conversation")
        router = get_conversation_task_router()
        routing_decision = router.route_message(
            text=clean_text,
            session_id=session_id,
            conversation_id=conversation_id,
            metadata=meta_dict,
        )
        self._last_routing_decision = routing_decision
        meta_dict["conversation_task_routing"] = routing_decision.to_dict()
        if metadata is not None:
            metadata["conversation_task_routing"] = routing_decision.to_dict()
        logger.info(
            f"[UnifiedInputPipeline] ConversationTaskRouter: {routing_decision.classification} "
            f"(task_id={routing_decision.task_id}, confidence={routing_decision.confidence:.2f}, reason={routing_decision.reason})"
        )

        # Handle AMBIGUOUS routing: request clarification directly
        if routing_decision.classification == "AMBIGUOUS":
            q_text = routing_decision.clarification_prompt or "Could you please clarify what you would like me to do?"
            logger.info(f"[UnifiedInputPipeline] Ambiguous routing clarification needed: '{q_text}'")
            try:
                from services.voice.speak import speak
                speak(q_text)
            except Exception as se:
                logger.debug(f"[UnifiedInputPipeline] Speak error: {se}")
            try:
                from core.user_event_stream import emit_user_event
                emit_user_event("SAM_RESPONSE", q_text)
            except Exception:
                pass
            acceptance_dur_ms = (time.time() - t0) * 1000
            emit_event("INPUT_ACCEPTED", {
                "request_id": req_id,
                "task_id": f"clarify_{req_id}",
                "source": norm_source,
                "text": clean_text,
                "status": "CLARIFICATION_REQUIRED",
                "latency_ms": acceptance_dur_ms,
                "routing": routing_decision.to_dict(),
            })
            self._complete_request(req_id, clean_text)
            return req_id

        # Orchestrator is the single authoritative decision maker for execution dispatch
        from core.orchestrator import get_orchestrator, OrchestrationDecisionType
        orchestrator = get_orchestrator()
        decision = orchestrator.process_turn(
            text=clean_text,
            source=norm_source,
            request_id=req_id,
            metadata=meta_dict
        )

        if decision.decision_type == OrchestrationDecisionType.NO_ACTION:
            logger.warning(f"[UnifiedInputPipeline] Received empty input from source={norm_source}. Discarding.")
            self._complete_request(req_id, clean_text)
            return req_id

        if decision.decision_type == OrchestrationDecisionType.INTERRUPT_TASK:
            logger.info(f"[TTS][INTERRUPT_REQUESTED] source=unified_input_pipeline reason={decision.reason}")
            from services.voice.speak import interrupt_speech
            interrupt_speech()
            acceptance_dur_ms = (time.time() - t0) * 1000
            emit_event("INPUT_ACCEPTED", {
                "request_id": req_id,
                "task_id": f"interrupt_{req_id}",
                "source": norm_source,
                "text": clean_text,
                "status": "INTERRUPTED",
                "latency_ms": acceptance_dur_ms
            })
            self._complete_request(req_id, clean_text)
            return req_id

        if decision.decision_type == OrchestrationDecisionType.CANCEL_TASK:
            logger.info(f"[TTS][INTERRUPT_REQUESTED] source=unified_input_pipeline reason={decision.reason}")
            from services.voice.speak import interrupt_speech
            interrupt_speech()
            if decision.target_goal_id:
                from core.pending_interaction import get_pending_interaction_manager
                get_pending_interaction_manager().cancel(decision.target_goal_id)
            acceptance_dur_ms = (time.time() - t0) * 1000
            emit_event("INPUT_ACCEPTED", {
                "request_id": req_id,
                "task_id": f"cancel_{req_id}",
                "source": norm_source,
                "text": clean_text,
                "status": "CANCELLED",
                "latency_ms": acceptance_dur_ms
            })
            self._complete_request(req_id, clean_text)
            return req_id

        if decision.decision_type == OrchestrationDecisionType.CONTINUE_TASK:
            logger.info(
                f"[UnifiedInputPipeline] Resuming existing goal {decision.target_goal_id} with slots={decision.filled_slots}"
            )
            from core.executive_agent import get_executive_agent
            agent = get_executive_agent()
            resumed = agent.resume_goal_with_clarification(
                goal_id=decision.target_goal_id,
                filled_slots=decision.filled_slots,
                follow_up_text=clean_text
            )
            acceptance_dur_ms = (time.time() - t0) * 1000
            emit_event("INPUT_ACCEPTED", {
                "request_id": req_id,
                "task_id": decision.target_task_id or f"task_{decision.target_goal_id[:8]}",
                "goal_id": decision.target_goal_id,
                "source": norm_source,
                "text": clean_text,
                "status": "RESUMED",
                "latency_ms": acceptance_dur_ms
            })
            logger.info(f"[UnifiedInputPipeline] Resumed existing goal {decision.target_goal_id} in {acceptance_dur_ms:.1f}ms")
            self._complete_request(req_id, clean_text)
            return req_id

        if decision.decision_type == OrchestrationDecisionType.CLARIFICATION_REQUIRED:
            q_text = decision.deterministic_response or "Could you please clarify?"
            logger.info(f"[UnifiedInputPipeline] Clarification needed: '{q_text}'")
            try:
                from services.voice.speak import speak
                speak(q_text)
            except Exception as se:
                logger.debug(f"[UnifiedInputPipeline] Speak error: {se}")
            try:
                from core.user_event_stream import emit_user_event
                emit_user_event("SAM_RESPONSE", q_text)
            except Exception:
                pass
            try:
                from core.event_bus import get_event_bus
                get_event_bus().publish("assistant_response", {"role": "sam", "content": q_text})
            except Exception:
                pass

            acceptance_dur_ms = (time.time() - t0) * 1000
            emit_event("INPUT_ACCEPTED", {
                "request_id": req_id,
                "task_id": decision.target_task_id or f"clarify_{req_id}",
                "goal_id": decision.target_goal_id,
                "source": norm_source,
                "text": clean_text,
                "status": "WAITING_FOR_USER",
                "latency_ms": acceptance_dur_ms
            })
            self._complete_request(req_id, clean_text)
            return req_id

        if decision.decision_type == OrchestrationDecisionType.CONVERSATION:
            resp_text = decision.deterministic_response
            if not resp_text and decision.delegate == "ConversationManager":
                try:
                    from core.conversation_manager import get_conversation_manager
                    cm = get_conversation_manager()
                    resp_text = cm.handle_message(clean_text, session_id=turn_session_id)
                except Exception as ce:
                    logger.debug(f"[UnifiedInputPipeline] ConversationManager notice: {ce}")
            resp_text = resp_text or "Understood."
            try:
                from services.voice.speak import speak
                speak(resp_text)
            except Exception:
                pass
            try:
                from core.user_event_stream import emit_user_event
                emit_user_event("SAM_RESPONSE", resp_text)
            except Exception:
                pass
            try:
                from core.event_bus import get_event_bus
                get_event_bus().publish("assistant_response", {"role": "sam", "content": resp_text})
            except Exception:
                pass

            acceptance_dur_ms = (time.time() - t0) * 1000
            emit_event("INPUT_ACCEPTED", {
                "request_id": req_id,
                "task_id": f"conv_{req_id}",
                "source": norm_source,
                "text": clean_text,
                "status": "COMPLETED",
                "latency_ms": acceptance_dur_ms
            })
            self._complete_request(req_id, clean_text)
            return req_id

        mode = get_runtime_mode()

        if norm_source == "TEXT" and mode == RuntimeMode.V2:
            # Mode V2: Sole execution through V2 Production Adapter
            threading.Thread(
                target=self._dispatch_v2_text,
                args=(clean_text, req_id, metadata, False),
                name=f"V2Dispatch-{req_id}",
                daemon=True,
            ).start()

            acceptance_dur_ms = (time.time() - t0) * 1000
            emit_event("INPUT_ACCEPTED", {
                "request_id": req_id,
                "task_id": f"task_v2_{req_id}",
                "source": norm_source,
                "text": clean_text,
                "status": "QUEUED_V2",
                "latency_ms": acceptance_dur_ms,
            })
            logger.info(f"[UnifiedInputPipeline] Accepted {norm_source} command into V2 in {acceptance_dur_ms:.1f}ms")
            self._complete_request(req_id, clean_text)
            return req_id

        # Canonical execution authority: TaskScheduler -> AgentHarness
        task_metadata = dict(metadata or {})
        if decision.deterministic_response:
            task_metadata["deterministic_response"] = decision.deterministic_response
            task_metadata["harness_managed"] = True
        task_metadata["execution_route"] = decision.execution_route.value
        task_metadata["execution_mode"] = decision.execution_mode.value
        task_metadata["delegate"] = "TaskScheduler" if decision.delegate in ("SamHarness", "TaskScheduler") else decision.delegate

        task = self._scheduler.create_task(
            command=decision.command,
            source=norm_source,
            request_id=req_id,
            metadata=task_metadata,
            pre_classified_intent=decision.intent_type,
            pre_classified_plan=list(decision.plan) if decision.plan else None,
            pre_classified_resources=list(decision.metadata.get("required_resources", [])) if decision.metadata else None,
            pre_classified_classification=decision.classification,
        )

        # In SHADOW mode for TEXT, run V2 dry-run asynchronously (zero duplicate side-effects)
        if norm_source == "TEXT" and mode == RuntimeMode.SHADOW:
            threading.Thread(
                target=self._dispatch_v2_text,
                args=(clean_text, req_id, metadata, True),
                name=f"V2ShadowDispatch-{req_id}",
                daemon=True,
            ).start()
            logger.info(f"[UnifiedInputPipeline] Enqueued parallel V2 SHADOW dry-run for req_id={req_id}")

        acceptance_dur_ms = (time.time() - t0) * 1000

        self._complete_request(req_id, clean_text)

        # Emit INPUT_ACCEPTED event to all frontends
        emit_event("INPUT_ACCEPTED", {
            "request_id": req_id,
            "task_id": task.task_id,
            "source": norm_source,
            "text": clean_text,
            "status": "QUEUED",
            "latency_ms": acceptance_dur_ms
        })

        logger.info(f"[UnifiedInputPipeline] Accepted {norm_source} command in {acceptance_dur_ms:.1f}ms -> task_id={task.task_id}")

        return req_id

    def _dispatch_v2_text(
        self,
        clean_text: str,
        req_id: str,
        metadata: Optional[Dict[str, Any]] = None,
        is_shadow: bool = False,
    ) -> None:
        """Runs V2 turn in background thread to satisfy the sub-10ms input acceptance contract."""
        try:
            from core.integration.production_adapter import get_v2_production_adapter
            adapter = get_v2_production_adapter()
            turn_meta = dict(metadata or {})
            turn_meta["request_id"] = req_id
            adapter.submit_text(clean_text, metadata=turn_meta, is_shadow=is_shadow)
        except Exception as exc:
            logger.error(f"[UnifiedInputPipeline][V2_DISPATCH_ERROR] {exc}", exc_info=True)

    def accept(
        self,
        source: str,
        text: str,
        metadata: Optional[Dict[str, Any]] = None
    ) -> str:
        """Alias for submit."""
        return self.submit(source=source, text=text, metadata=metadata)


_unified_pipeline_instance: Optional[UnifiedInputPipeline] = None
_pipeline_lock = threading.Lock()


def get_unified_pipeline() -> UnifiedInputPipeline:
    global _unified_pipeline_instance
    if _unified_pipeline_instance is None:
        with _pipeline_lock:
            if _unified_pipeline_instance is None:
                _unified_pipeline_instance = UnifiedInputPipeline()
    return _unified_pipeline_instance
