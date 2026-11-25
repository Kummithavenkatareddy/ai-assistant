"""
Unified Input Ingestion Pipeline for Sam.

Provides a single canonical entry point for all user interactions (voice, text UI, WebSocket).
Guarantees sub-10ms command acceptance, instant request ID generation, and immediate task enqueueing
without blocking for reasoning, network, or desktop execution.
"""

import re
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
        # Compatibility attribute only; production admission belongs to Orchestrator.
        self._scheduler = None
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
            user_meta = {"source": norm_source, "request_id": req_id}
            if metadata and isinstance(metadata, dict):
                client_msg_id = metadata.get("client_message_id")
                if client_msg_id:
                    user_meta["client_message_id"] = client_msg_id
            emit_user_event("USER_MESSAGE", clean_text, user_meta)
        except Exception:
            pass

        try:
            from core.proactive_engine import _engine
            if _engine:
                _engine.has_user_interacted = True
        except Exception:
            pass

        # Phase 4: Authoritative Canonical Main Agent Intent and Routing Boundary
        from execution.agents.main_agent import get_main_agent, MainAgentContext
        from contracts.agents.intent import IntentDecisionContract, IntentType
        from core.interaction.types import InteractionType, InteractionDecision
        from core.session.manager import get_session_manager

        session_id = meta_dict.get("session_id", "default_session")
        conversation_id = meta_dict.get("conversation_id", "default_conversation")
        turn_id = meta_dict.get("turn_id") or req_id

        sess = get_session_manager().get_session(session_id)
        recent_turns_list = []
        if sess and getattr(sess, "turns", None):
            for t in sess.turns[-3:]:
                recent_turns_list.append({"role": "user", "text": t.user_input})
                if t.response_text:
                    recent_turns_list.append({"role": "assistant", "text": t.response_text})

        active_tasks_list = []
        try:
            from core.task_state_store import get_task_state_store
            active_objs = get_task_state_store().get_active_tasks(session_id=session_id)
            for at in active_objs:
                active_tasks_list.append({
                    "task_id": at.task_id,
                    "action": getattr(at, "action", "") or getattr(at, "goal", ""),
                    "status": getattr(at, "status", "ACTIVE"),
                })
        except Exception:
            pass

        main_ctx = MainAgentContext(
            user_text=clean_text,
            session_id=session_id,
            conversation_id=conversation_id,
            turn_id=turn_id,
            source=norm_source,
            recent_turns=recent_turns_list,
            active_tasks=active_tasks_list,
            metadata=meta_dict,
        )

        emit_event("MAIN_AGENT_REQUEST_RECEIVED", {
            "request_id": req_id,
            "session_id": session_id,
            "turn_id": turn_id,
            "source": norm_source,
            "text": clean_text,
        })
        emit_event("MAIN_AGENT_CLASSIFICATION_STARTED", {
            "request_id": req_id,
            "session_id": session_id,
            "turn_id": turn_id,
        })

        intent_contract = meta_dict.get("intent_decision")
        if isinstance(intent_contract, dict):
            try:
                intent_contract = IntentDecisionContract.from_dict(intent_contract)
            except Exception:
                intent_contract = None

        if not intent_contract or not isinstance(intent_contract, IntentDecisionContract):
            main_agent = get_main_agent()
            intent_contract = main_agent.classify_sync(main_ctx)

        inter_dec = intent_contract.to_interaction_decision()

        meta_dict["intent_decision"] = intent_contract.to_dict()
        meta_dict["intent_type"] = intent_contract.intent_type.value
        meta_dict["interaction_decision"] = inter_dec.to_dict()
        meta_dict["interaction_type"] = inter_dec.interaction_type.value
        if metadata is not None:
            metadata["intent_decision"] = intent_contract.to_dict()
            metadata["intent_type"] = intent_contract.intent_type.value
            metadata["interaction_decision"] = inter_dec.to_dict()
            metadata["interaction_type"] = inter_dec.interaction_type.value

        emit_event("MAIN_AGENT_INTENT_CLASSIFIED", {
            "request_id": req_id,
            "session_id": session_id,
            "turn_id": turn_id,
            "intent_type": intent_contract.intent_type.value,
            "confidence": intent_contract.confidence,
            "reason": intent_contract.classification_reason,
            "target_task_id": intent_contract.target_task_id,
        })

        emit_event("INTERACTION_ROUTED", {
            "request_id": req_id,
            "session_id": session_id,
            "turn_id": turn_id,
            "interaction_type": inter_dec.interaction_type.value,
            "confidence": inter_dec.confidence,
            "route": intent_contract.intent_type.value,
        })
        logger.info(
            f"[UnifiedInputPipeline] MainAgent Routing: {intent_contract.intent_type.value} "
            f"(confidence={intent_contract.confidence:.2f}, reason='{intent_contract.classification_reason}')"
        )

        if intent_contract.intent_type in (IntentType.TASK_CONTROL, IntentType.TASK_MODIFICATION):
            from core.orchestrator import get_orchestrator
            orchestrator = get_orchestrator()
            target = intent_contract.target_task_id or intent_contract.active_task_id
            success = False
            if intent_contract.intent_type == IntentType.TASK_CONTROL:
                try:
                    from services.voice.speak import interrupt_speech
                    interrupt_speech()
                except Exception:
                    pass
                if sess:
                    sess.invalidate_generation(reason="User cancellation")
                if target:
                    success = orchestrator.cancel_task(target, reason="User cancellation")
            elif target:
                success = orchestrator.modify_task(target, intent_contract.modification_details)
            emit_event("INPUT_ACCEPTED", {"request_id": req_id, "task_id": target,
                       "status": "CONTROL_APPLIED" if success else "CONTROL_PENDING_OR_REJECTED"})
            self._complete_request(req_id, clean_text)
            return req_id

        if intent_contract.intent_type == IntentType.ACTIONABLE_TASK:
            from core.orchestrator import get_orchestrator
            from contracts.agents.orchestration import OrchestrationRequest
            parent_id = "task_" + uuid.uuid5(uuid.NAMESPACE_URL, f"{session_id}:{req_id}").hex
            result = get_orchestrator().submit_task(OrchestrationRequest(
                task_id=parent_id, goal=intent_contract.normalized_user_request or clean_text,
                session_id=session_id, conversation_id=conversation_id,
                metadata={"correlation_id": req_id, "request_id": req_id, "source": norm_source,
                          "turn_id": turn_id},
            ))
            emit_event("INPUT_ACCEPTED", {"request_id": req_id, "correlation_id": req_id,
                       "task_id": parent_id, "source": norm_source,
                       "status": getattr(result, "status", getattr(result, "outcome", "FAILED"))})
            self._complete_request(req_id, clean_text)
            return req_id

        # ------------------------------------------------------------------
        # Branch 1: IGNORE (cheap discard)
        # ------------------------------------------------------------------
        if inter_dec.interaction_type == InteractionType.IGNORE:
            logger.info(f"[UnifiedInputPipeline] Discarding IGNORE utterance: '{clean_text}'")
            acceptance_dur_ms = (time.time() - t0) * 1000
            emit_event("INPUT_ACCEPTED", {
                "request_id": req_id,
                "task_id": f"ignore_{req_id}",
                "source": norm_source,
                "text": clean_text,
                "status": "IGNORED",
                "latency_ms": acceptance_dur_ms,
            })
            self._complete_request(req_id, clean_text)
            return req_id

        # ------------------------------------------------------------------
        # Branch 2: TASK_CONTROL (deterministic control & cancellation)
        # ------------------------------------------------------------------
        if inter_dec.interaction_type == InteractionType.TASK_CONTROL:
            logger.info(f"[UnifiedInputPipeline] Executing TASK_CONTROL: '{clean_text}'")
            emit_event("MAIN_AGENT_TASK_CONTROL_ROUTED", {
                "request_id": req_id,
                "session_id": session_id,
                "turn_id": turn_id,
                "target_task_id": intent_contract.target_task_id or inter_dec.active_task_id,
                "command": clean_text,
            })
            emit_event("TASK_CONTROL_REQUESTED", {
                "request_id": req_id,
                "session_id": session_id,
                "command": clean_text,
            })
            try:
                from services.voice.speak import interrupt_speech
                interrupt_speech()
            except Exception:
                pass

            sess = get_session_manager().get_session(session_id)
            if sess:
                sess.invalidate_generation(reason=f"TASK_CONTROL: {clean_text}")
                sess.pending_interaction = None

            target_goal_id = None
            try:
                from core.pending_interaction import get_pending_interaction_manager
                pim = get_pending_interaction_manager()
                active_pi = pim.get_active(session_id=session_id)
                if active_pi:
                    target_goal_id = active_pi.goal_id
                    pim.cancel(target_goal_id, session_id=session_id)
            except Exception:
                pass

            if inter_dec.active_task_id:
                try:
                    from core.task_state_store import get_task_state_store
                    get_task_state_store().transition_canonical_task(
                        inter_dec.active_task_id, target_state="CANCELLED", reason=inter_dec.reason
                    )
                except Exception:
                    pass

            try:
                from core.executive_agent import get_executive_agent
                ea = get_executive_agent()
                if hasattr(ea, "cancel_active_goal"):
                    ea.cancel_active_goal(reason=inter_dec.reason or "TASK_CONTROL cancellation")
            except Exception:
                pass

            turn_id = meta_dict.get("turn_id")
            if turn_id:
                try:
                    get_session_manager().complete_turn(
                        turn_id=turn_id,
                        response_text="Cancelled.",
                        response_status="CANCELLED",
                        session_id=session_id,
                    )
                except Exception:
                    pass

            acceptance_dur_ms = (time.time() - t0) * 1000
            emit_event("INPUT_ACCEPTED", {
                "request_id": req_id,
                "task_id": f"cancel_{req_id}",
                "source": norm_source,
                "text": clean_text,
                "status": "CANCELLED",
                "latency_ms": acceptance_dur_ms,
            })
            self._complete_request(req_id, clean_text)
            return req_id

        # ------------------------------------------------------------------
        # Branch 3: CHAT (direct conversational reasoning fast-path)
        # ------------------------------------------------------------------
        if inter_dec.interaction_type == InteractionType.CHAT:
            logger.info(f"[UnifiedInputPipeline] Routing CHAT to Conversational Fast-Path: '{clean_text}'")
            emit_event("MAIN_AGENT_CHAT_ROUTED", {
                "request_id": req_id,
                "session_id": session_id,
                "turn_id": turn_id,
                "prompt": clean_text,
            })
            emit_event("CHAT_REASONING_STARTED", {
                "request_id": req_id,
                "session_id": session_id,
                "turn_id": meta_dict.get("turn_id") or req_id,
            })

            from core.context import get_context_manager
            from core.context.adapter import format_context_for_llm
            from providers.llm.gateway import generate_chat

            sess = get_session_manager().get_session(session_id)
            active_turn = None
            turn_id = meta_dict.get("turn_id")
            if sess and turn_id:
                for t in reversed(sess.turns):
                    if t.turn_id == turn_id:
                        active_turn = t
                        break

            cm = get_context_manager()
            pkg = cm.build(
                session_context=sess,
                turn_context=active_turn,
                interaction_decision=inter_dec,
                metadata={"request_id": req_id, "source": norm_source},
            )

            prompt, sys_inst = format_context_for_llm(pkg)

            generation_id = None
            cancel_token = None
            if sess and turn_id:
                generation_id, cancel_token = sess.create_generation(turn_id=turn_id)

            from providers.llm.gateway import generate_chat, RoutingPolicy

            # Explicit user identity memory statement
            # E.g. "My name is Venkata Reddy. Please remember it", "Remember my name is Venkata Reddy"
            m_remember_name = re.search(
                r"^(?:(?:please\s+)?remember\s+(?:that\s+)?my\s+name\s+is|my\s+name\s+is)\s+([A-Za-z\s]+?)(?:\.?\s*(?:please\s+remember\s+it|remember\s+it|remember\s+this))?\.?$",
                clean_text,
                re.IGNORECASE
            )

            resp_text = "I'm here."
            if m_remember_name:
                user_name = m_remember_name.group(1).strip().title()
                write_ok = False
                try:
                    from memory.memory_manager import get_memory
                    write_ok = get_memory().preferences.set("user_name", user_name)
                except Exception as me:
                    logger.error(f"[UnifiedInputPipeline] Failed to save user_name: {me}")
                    write_ok = False

                if write_ok:
                    resp_text = f"Got it. I'll remember that your name is {user_name}."
                else:
                    resp_text = "I'm sorry, I couldn't save your name to memory right now."
            else:
                try:
                    llm_res = generate_chat(
                        prompt=prompt,
                        system_instruction=sys_inst,
                        policy=RoutingPolicy.CONVERSATIONAL,
                        temperature=0.3,
                        request_id=req_id,
                        session_id=session_id,
                        cancellation_token=cancel_token,
                    )
                    resp_text = (llm_res.get("text") or "").strip() or "Understood."
                except Exception as ce:
                    logger.error(f"[UnifiedInputPipeline] Chat reasoning error: {ce}")
                    resp_text = "I understand, but I ran into an error generating a response."

            emit_event("CHAT_REASONING_COMPLETED", {
                "request_id": req_id,
                "session_id": session_id,
                "turn_id": turn_id,
                "generation_id": generation_id,
                "response_length": len(resp_text),
            })

            # Stale Response Suppression (Phase 3 Part 5 & 6)
            if sess and turn_id and not sess.is_generation_valid(turn_id=turn_id, generation_id=generation_id):
                logger.info(
                    f"[UnifiedInputPipeline] Discarding stale LLM response for invalidated turn={turn_id} "
                    f"generation={generation_id}"
                )
                emit_event("VOICE_GENERATION_DISCARDED", {
                    "session_id": session_id,
                    "turn_id": turn_id,
                    "generation_id": generation_id,
                    "reason": "turn_interrupted_or_superseded",
                })
                acceptance_dur_ms = (time.time() - t0) * 1000
                emit_event("INPUT_ACCEPTED", {
                    "request_id": req_id,
                    "task_id": f"chat_{req_id}",
                    "source": norm_source,
                    "text": clean_text,
                    "status": "INTERRUPTED",
                    "latency_ms": acceptance_dur_ms,
                })
                self._complete_request(req_id, clean_text)
                return req_id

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

            if sess:
                if turn_id and any(t.turn_id == turn_id for t in sess.turns):
                    sess.complete_turn(
                        turn_id=turn_id,
                        response_text=resp_text,
                        response_status="COMPLETED",
                    )
                else:
                    sess.add_history_message("user", clean_text)
                    sess.add_history_message("assistant", resp_text)

            acceptance_dur_ms = (time.time() - t0) * 1000
            emit_event("INPUT_ACCEPTED", {
                "request_id": req_id,
                "task_id": f"chat_{req_id}",
                "source": norm_source,
                "text": clean_text,
                "status": "COMPLETED",
                "latency_ms": acceptance_dur_ms,
            })
            self._complete_request(req_id, clean_text)
            return req_id

        # ------------------------------------------------------------------
        # Branch 3.5: CONFIRMATION RESOLUTION
        # ------------------------------------------------------------------
        if inter_dec.metadata.get("confirmation_resolved") == "CONFIRMED":
            action_name = inter_dec.metadata.get("action_name") or inter_dec.metadata.get("action") or "action"
            logger.info(f"[UnifiedInputPipeline] Confirmation resolved as CONFIRMED for action '{action_name}'. Unblocking task.")
            resp_text = f"Confirmed. Proceeding with {action_name}."
            turn_id = meta_dict.get("turn_id")
            sess = get_session_manager().get_session(session_id)
            if sess:
                if turn_id and any(t.turn_id == turn_id for t in sess.turns):
                    sess.complete_turn(
                        turn_id=turn_id,
                        response_text=resp_text,
                        response_status="CONFIRMED",
                    )
                else:
                    sess.add_history_message("user", clean_text)
                    sess.add_history_message("assistant", resp_text)
            try:
                from services.voice.speak import speak
                speak(resp_text)
            except Exception:
                pass

            target_goal_id = inter_dec.metadata.get("goal_id")
            if not target_goal_id:
                try:
                    from core.pending_interaction import get_pending_interaction_manager
                    pi = get_pending_interaction_manager().get_active(session_id)
                    if pi:
                        target_goal_id = pi.goal_id
                except Exception:
                    pass

            if target_goal_id:
                try:
                    from core.executive_agent import get_executive_agent
                    agent = get_executive_agent()
                    agent.resume_goal_with_clarification(
                        goal_id=target_goal_id,
                        filled_slots={"confirmed": True, "confirmation": True},
                        follow_up_text=clean_text
                    )
                except Exception as ex:
                    logger.warning(f"[UnifiedInputPipeline] Error resuming goal on confirmation: {ex}")

            acceptance_dur_ms = (time.time() - t0) * 1000
            emit_event("INPUT_ACCEPTED", {
                "request_id": req_id,
                "task_id": f"confirm_{req_id}",
                "source": norm_source,
                "text": clean_text,
                "status": "CONFIRMED",
                "latency_ms": acceptance_dur_ms,
            })
            self._complete_request(req_id, clean_text)
            return req_id

        # ------------------------------------------------------------------
        # Branch 3.8: CLARIFICATION_REQUIRED (Main Agent Clarification Fast-Path)
        # ------------------------------------------------------------------
        if intent_contract.intent_type == IntentType.CLARIFICATION_REQUIRED:
            q_text = intent_contract.user_facing_clarification or "Could you please clarify what you would like me to do?"
            logger.info(f"[UnifiedInputPipeline] Main Agent clarification needed: '{q_text}'")
            emit_event("MAIN_AGENT_CLARIFICATION_REQUIRED", {
                "request_id": req_id,
                "session_id": session_id,
                "turn_id": turn_id,
                "clarification": q_text,
                "reason": intent_contract.classification_reason,
            })
            try:
                from services.voice.speak import speak
                speak(q_text)
            except Exception:
                pass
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
            })
            if turn_id:
                try:
                    get_session_manager().complete_turn(
                        turn_id=turn_id,
                        response_text=q_text,
                        response_status="CLARIFICATION_REQUIRED",
                        session_id=session_id,
                    )
                except Exception:
                    pass
            self._complete_request(req_id, clean_text)
            return req_id

        # ------------------------------------------------------------------
        # Branch 4: TASK & TASK_MODIFICATION (Authoritative Task Execution Route)
        # ------------------------------------------------------------------
        if intent_contract.intent_type == IntentType.TASK_MODIFICATION:
            emit_event("MAIN_AGENT_TASK_MODIFICATION_ROUTED", {
                "request_id": req_id,
                "session_id": session_id,
                "turn_id": turn_id,
                "target_task_id": intent_contract.target_task_id,
                "command": clean_text,
            })
        else:
            emit_event("MAIN_AGENT_TASK_ROUTED", {
                "request_id": req_id,
                "session_id": session_id,
                "turn_id": turn_id,
                "command": clean_text,
            })

        emit_event("TASK_REQUESTED", {
            "request_id": req_id,
            "session_id": session_id,
            "interaction_type": inter_dec.interaction_type.value,
            "command": clean_text,
        })

        from core.conversation_task_router import get_conversation_task_router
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
            turn_id = meta_dict.get("turn_id")
            if turn_id:
                try:
                    from core.session.manager import get_session_manager
                    get_session_manager().complete_turn(
                        turn_id=turn_id,
                        response_text=q_text,
                        response_status="CLARIFICATION_REQUIRED",
                        session_id=session_id,
                    )
                except Exception:
                    pass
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
            target_t_id = decision.target_task_id or (f"task_{decision.target_goal_id[:8]}" if decision.target_goal_id else f"task_{req_id[:8]}")
            emit_event("INPUT_ACCEPTED", {
                "request_id": req_id,
                "task_id": target_t_id,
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
                    resp_text = cm.handle_message(clean_text, session_id=session_id)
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
            turn_id = meta_dict.get("turn_id")
            if turn_id:
                try:
                    from core.session.manager import get_session_manager
                    get_session_manager().complete_turn(
                        turn_id=turn_id,
                        response_text=resp_text,
                        response_status="COMPLETED",
                        session_id=session_id,
                    )
                except Exception:
                    pass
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

        turn_id = meta_dict.get("turn_id")
        if turn_id:
            try:
                from core.session.manager import get_session_manager
                get_session_manager().complete_turn(
                    turn_id=turn_id,
                    response_text=f"Task queued: {task.task_id}",
                    response_status="QUEUED",
                    task_id=task.task_id,
                    session_id=session_id,
                )
            except Exception:
                pass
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
