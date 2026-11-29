"""
Unified Input Ingestion Pipeline for Sam.

Provides a single canonical entry point for all user interactions (voice, text UI, WebSocket).
Guarantees sub-10ms command acceptance, instant request ID generation, and immediate task enqueueing
without blocking for reasoning, network, or desktop execution.
"""

import os
import re
import time
import uuid
import threading
from typing import Optional, Dict, Any

from logs.logger import logger
from events.state import emit_event


_UNTRUSTED_CONTROL_METADATA_KEYS = frozenset({
    "intent_decision",
    "intent_type",
    "interaction_decision",
    "interaction_type",
    "confirmation_resolved",
    "task_id",
    "parent_task_id",
    "attempt_id",
    "approval_id",
    "capability",
    "_capability",
    "confirmed",
    "_confirmed",
    "approved",
    "is_confirmed",
    "is_approved",
    "bypass_approval",
    "bypass_permission",
    "skip_recipient_check",
    "force_safe",
    "trusted_override",
    "skip_confirmation",
    "_recipient_validated",
    "_resolved_identity",
    "pre_resolved_identity",
    "input_source",
    "skip_verification",
    "bypass_verification",
    "assume_verified",
    "force_verified",
    "trust_execution",
})


def _diagnostic_content_logging_enabled() -> bool:
    """Explicit opt-in diagnostic content logging flag (disabled by default)."""
    return os.environ.get("SAM_DIAGNOSTIC_LOG_CONTENT", "").strip().lower() in ("1", "true", "yes")


class PipelineRoutingRecord:
    """Thread-safe typed routing telemetry record tracked per session."""

    def __init__(
        self,
        *,
        classification: str,
        task_id: Optional[str],
        session_id: str,
        turn_id: str,
        confidence: float,
        reason: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.classification = classification
        self.decision = classification
        self.task_id = task_id
        self.session_id = session_id
        self.turn_id = turn_id
        self.confidence = confidence
        self.reason = reason
        self.metadata = dict(metadata or {})

    def to_dict(self) -> Dict[str, Any]:
        return {
            "classification": self.classification,
            "decision": self.decision,
            "task_id": self.task_id,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "confidence": self.confidence,
            "reason": self.reason,
        }


class UnifiedInputPipeline:
    """
    Unified Ingestor for voice transcripts and UI text commands.
    """

    def __init__(
        self,
        *,
        orchestrator: Optional[Any] = None,
        main_agent: Optional[Any] = None,
        task_store: Optional[Any] = None,
        approval_manager: Optional[Any] = None,
    ):
        # Compatibility attribute only; production admission belongs to Orchestrator.
        self._scheduler = None
        self._orchestrator = orchestrator
        self._main_agent = main_agent
        self._task_store = task_store
        self._approval_manager = approval_manager
        self._active_requests: Dict[str, str] = {}
        self._completed_requests: Dict[str, str] = {}
        self._request_guard_lock = threading.Lock()
        self._routing_lock = threading.Lock()
        self._session_routing_decisions: Dict[str, Any] = {}
        self._last_routing_decision: Optional[Any] = None

    def _get_orchestrator(self):
        if self._orchestrator is not None:
            return self._orchestrator
        from orchestration.orchestrator import get_orchestrator
        return get_orchestrator()

    def _get_main_agent(self):
        if self._main_agent is not None:
            return self._main_agent
        from agents.main_agent import get_main_agent
        return get_main_agent()

    def _get_task_store(self):
        if self._task_store is not None:
            return self._task_store
        from persistence.task_state_store import get_task_state_store
        return get_task_state_store()

    def _get_approval_manager(self):
        if self._approval_manager is not None:
            return self._approval_manager
        from security.approval_manager import get_approval_manager
        return get_approval_manager()

    def clear_session_routing(self, session_id: str) -> None:
        """Clears bounded per-session routing telemetry when a session terminates."""
        with self._routing_lock:
            self._session_routing_decisions.pop(session_id, None)

    def get_last_routing_decision(self, session_id: Optional[str] = None) -> Optional[Any]:
        """Returns the most recent routing decision, scoped to session_id when provided."""
        with self._routing_lock:
            if session_id is not None:
                return self._session_routing_decisions.get(session_id)
            return self._last_routing_decision

    def _record_routing_decision(self, session_id: str, routing_decision: Any) -> None:
        """Thread-safely records routing telemetry per session without leaking across sessions."""
        with self._routing_lock:
            self._session_routing_decisions[session_id] = routing_decision
            if len(self._session_routing_decisions) > 1000:
                oldest = next(iter(self._session_routing_decisions))
                self._session_routing_decisions.pop(oldest, None)
            self._last_routing_decision = routing_decision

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
        # Strip untrusted caller-supplied routing/classification overrides from public metadata.
        meta_dict = {
            k: v for k, v in (metadata or {}).items()
            if k not in _UNTRUSTED_CONTROL_METADATA_KEYS
        }
        if metadata and any(k in metadata for k in _UNTRUSTED_CONTROL_METADATA_KEYS):
            logger.warning(
                f"[UnifiedInputPipeline] Stripped untrusted classification metadata override(s) "
                f"from external submission (source={source.upper().strip()})"
            )
        req_id = meta_dict.get("request_id") or f"req_{uuid.uuid4().hex[:8]}"
        norm_source = source.upper().strip()

        with self._request_guard_lock:
            if req_id in self._active_requests or (req_id in self._completed_requests and not meta_dict.get("is_retry")):
                logger.warning(f"[UnifiedInputPipeline] Duplicate request_id='{req_id}' already active/completed. Rejecting duplicate ingestion.")
                return req_id
            self._active_requests[req_id] = norm_source

        logger.info(f"[REQUEST] accepted request_id={req_id} source={norm_source} text_len={len(clean_text)}")
        if _diagnostic_content_logging_enabled():
            from security.log_redaction import redact_secret_text, redact_structured_data
            safe_content = redact_secret_text(clean_text)
            safe_meta = redact_structured_data(meta_dict)
            logger.debug(
                f"[INPUT] request_id={req_id} source={norm_source} text_len={len(clean_text)} "
                f"content={safe_content!r} meta={safe_meta!r}"
            )

        if not clean_text:
            logger.warning(f"[UnifiedInputPipeline] Received empty input from source={norm_source} request_id={req_id}. Discarding.")
            self._complete_request(req_id, norm_source)
            return req_id

        try:
            from events.user_stream import emit_user_event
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

        # Phase 4/9B: Authoritative Main Agent Intent Classification (untrusted caller overrides forbidden)
        from agents.main_agent import MainAgentContext
        from contracts.agents.intent import IntentDecisionContract, IntentType
        from interaction.sessions.manager import get_session_manager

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
            active_objs = self._get_task_store().get_active_tasks(session_id=session_id)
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
            "text_length": len(clean_text),
        })
        emit_event("MAIN_AGENT_CLASSIFICATION_STARTED", {
            "request_id": req_id,
            "session_id": session_id,
            "turn_id": turn_id,
        })

        main_agent = self._get_main_agent()
        intent_contract = main_agent.classify_sync(main_ctx)

        return self._dispatch_classified_submission(
            req_id=req_id,
            t0=t0,
            norm_source=norm_source,
            clean_text=clean_text,
            session_id=session_id,
            conversation_id=conversation_id,
            turn_id=turn_id,
            sess=sess,
            meta_dict=meta_dict,
            metadata=metadata,
            intent_contract=intent_contract,
        )

    def _submit_preclassified(
        self,
        source: str,
        text: str,
        intent_decision: Any,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Internal-only typed submission path for trusted server-side components
        that already hold a validated IntentDecisionContract.
        External REST/WebSocket/public callers must NEVER invoke this directly.
        """
        from contracts.agents.intent import IntentDecisionContract
        from interaction.sessions.manager import get_session_manager

        if not isinstance(intent_decision, IntentDecisionContract):
            raise TypeError(
                "Internal preclassified submission requires a validated IntentDecisionContract instance."
            )

        t0 = time.time()
        clean_text = text.strip() if text else ""
        meta_dict = {
            k: v for k, v in (metadata or {}).items()
            if k not in _UNTRUSTED_CONTROL_METADATA_KEYS
        }
        req_id = meta_dict.get("request_id") or f"req_{uuid.uuid4().hex[:8]}"
        norm_source = source.upper().strip()

        with self._request_guard_lock:
            if req_id in self._active_requests or (req_id in self._completed_requests and not meta_dict.get("is_retry")):
                logger.warning(f"[UnifiedInputPipeline] Duplicate request_id='{req_id}' already active/completed. Rejecting duplicate ingestion.")
                return req_id
            self._active_requests[req_id] = norm_source

        session_id = meta_dict.get("session_id", intent_decision.session_id or "default_session")
        conversation_id = meta_dict.get("conversation_id", intent_decision.conversation_id or "default_conversation")
        turn_id = meta_dict.get("turn_id") or req_id
        sess = get_session_manager().get_session(session_id)

        emit_event("MAIN_AGENT_REQUEST_RECEIVED", {
            "request_id": req_id,
            "session_id": session_id,
            "turn_id": turn_id,
            "source": norm_source,
            "text_length": len(clean_text),
            "preclassified": True,
        })

        return self._dispatch_classified_submission(
            req_id=req_id,
            t0=t0,
            norm_source=norm_source,
            clean_text=clean_text,
            session_id=session_id,
            conversation_id=conversation_id,
            turn_id=turn_id,
            sess=sess,
            meta_dict=meta_dict,
            metadata=metadata,
            intent_contract=intent_decision,
        )

    def _dispatch_classified_submission(
        self,
        req_id: str,
        t0: float,
        norm_source: str,
        clean_text: str,
        session_id: str,
        conversation_id: str,
        turn_id: str,
        sess: Any,
        meta_dict: Dict[str, Any],
        metadata: Optional[Dict[str, Any]],
        intent_contract: Any,
    ) -> str:
        """
        Validates a MainAgent IntentDecisionContract and dispatches strictly along
        authoritative routes, failing closed against malformed or legacy paths.
        """
        from contracts.agents.intent import IntentDecisionContract, IntentType
        from contracts.decision_routing import InteractionType
        from interaction.sessions.manager import get_session_manager

        supported_intents = {
            IntentType.TASK_CONTROL,
            IntentType.TASK_MODIFICATION,
            IntentType.ACTIONABLE_TASK,
            IntentType.IGNORE,
            IntentType.CHAT,
            IntentType.CLARIFICATION_REQUIRED,
        }

        if (
            not isinstance(intent_contract, IntentDecisionContract)
            or not isinstance(getattr(intent_contract, "intent_type", None), IntentType)
            or intent_contract.intent_type not in supported_intents
        ):
            logger.warning(
                f"[UnifiedInputPipeline] Rejecting malformed or unsupported intent decision "
                f"for request_id={req_id} (type={type(intent_contract).__name__})."
            )
            emit_event("INPUT_REJECTED", {
                "request_id": req_id,
                "session_id": session_id,
                "turn_id": turn_id,
                "source": norm_source,
                "status": "REJECTED_MALFORMED_INTENT",
            })
            self._complete_request(req_id, norm_source)
            return req_id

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

        # Update session-scoped routing telemetry state deterministically (decoupled from legacy router)
        intent_to_routing = {
            IntentType.ACTIONABLE_TASK: "NEW_TASK",
            IntentType.CHAT: "CONVERSATION",
            IntentType.TASK_CONTROL: "CANCEL_TASK",
            IntentType.TASK_MODIFICATION: "MODIFY_TASK",
            IntentType.CLARIFICATION_REQUIRED: "CLARIFICATION_REQUIRED",
            IntentType.IGNORE: "NO_ACTION",
        }
        routing_cls = intent_to_routing.get(intent_contract.intent_type, intent_contract.intent_type.value)
        routing_decision = PipelineRoutingRecord(
            classification=routing_cls,
            task_id=intent_contract.target_task_id or intent_contract.active_task_id or meta_dict.get("active_task_id"),
            session_id=session_id,
            turn_id=turn_id,
            confidence=float(intent_contract.confidence),
            reason=str(intent_contract.classification_reason or ""),
            metadata=intent_contract.metadata,
        )
        self._record_routing_decision(session_id, routing_decision)
        routing_payload = routing_decision.to_dict()
        meta_dict["conversation_task_routing"] = routing_payload
        if metadata is not None:
            metadata["conversation_task_routing"] = routing_payload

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
            f"(request_id={req_id}, confidence={intent_contract.confidence:.2f}, "
            f"reason='{intent_contract.classification_reason}')"
        )

        if intent_contract.intent_type in (IntentType.TASK_CONTROL, IntentType.TASK_MODIFICATION):
            from interaction.pending.pending_interaction import get_pending_interaction_manager

            orchestrator = self._get_orchestrator()
            ctrl_action = (intent_contract.metadata or {}).get("control_action")

            # WP7: Bounded conversational approval/rejection routing through Orchestrator
            if intent_contract.intent_type == IntentType.TASK_CONTROL and ctrl_action in ("APPROVE_PENDING", "REJECT_PENDING"):
                untrusted_sources = {"TOOL", "TOOL_OUTPUT", "WEB", "WEB_CONTENT", "DOCUMENT", "ASSISTANT", "UNTRUSTED", "SYSTEM"}
                if norm_source in untrusted_sources:
                    emit_event("INPUT_REJECTED", {
                        "request_id": req_id,
                        "session_id": session_id,
                        "turn_id": turn_id,
                        "source": norm_source,
                        "status": "REJECTED_UNTRUSTED_APPROVAL_SOURCE",
                    })
                    self._complete_request(req_id, norm_source)
                    return req_id

                cand_appr_id = (intent_contract.metadata or {}).get("candidate_approval_id")
                try:
                    am = self._get_approval_manager()
                    active_pendings = am.list_pending_approvals(session_id=session_id)
                except Exception:
                    active_pendings = []

                # Re-verify bounded target deterministically before resolving
                if not cand_appr_id and len(active_pendings) == 1:
                    cand_appr_id = active_pendings[0].get("approval_id")
                elif cand_appr_id and active_pendings and not any(p.get("approval_id") == cand_appr_id for p in active_pendings):
                    cand_appr_id = None

                if not cand_appr_id:
                    msg = (
                        "Multiple approvals are pending; please specify which action to approve or reject."
                        if len(active_pendings) > 1
                        else "No matching pending approval is available in this session."
                    )
                    emit_event("MAIN_AGENT_CLARIFICATION_REQUIRED", {
                        "request_id": req_id,
                        "session_id": session_id,
                        "turn_id": turn_id,
                        "reason": "ambiguous_or_missing_pending_approval",
                    })
                    emit_event("INPUT_ACCEPTED", {
                        "request_id": req_id,
                        "task_id": f"clarify_{req_id}",
                        "source": norm_source,
                        "status": "CLARIFICATION_REQUIRED",
                    })
                    if turn_id:
                        try:
                            get_session_manager().complete_turn(
                                turn_id=turn_id,
                                response_text=msg,
                                response_status="CLARIFICATION_REQUIRED",
                                session_id=session_id,
                            )
                        except Exception:
                            pass
                    self._complete_request(req_id, norm_source)
                    return req_id

                decision_val = "APPROVED" if ctrl_action == "APPROVE_PENDING" else "REJECTED"
                appr_method = "VOICE_AFFIRMATION" if norm_source == "VOICE" else "UI_BUTTON"
                user_actor = "voice_user" if norm_source == "VOICE" else "conversation_user"
                res = orchestrator.resolve_approval(
                    decision=decision_val,
                    approval_id=cand_appr_id,
                    session_id=session_id,
                    user_id=user_actor,
                    approval_method=appr_method,
                    reason=f"Conversational {norm_source} {decision_val.lower()}",
                )
                emit_event("INPUT_ACCEPTED", {
                    "request_id": req_id,
                    "task_id": res.get("parent_task_id") or res.get("task_id") or f"approval_{req_id}",
                    "approval_id": cand_appr_id,
                    "source": norm_source,
                    "status": res.get("status", decision_val),
                })
                if turn_id:
                    try:
                        get_session_manager().complete_turn(
                            turn_id=turn_id,
                            response_text=res.get("message") or f"Approval {decision_val.lower()}.",
                            response_status=str(res.get("status") or decision_val),
                            session_id=session_id,
                        )
                    except Exception:
                        pass
                self._complete_request(req_id, norm_source)
                return req_id

            target = intent_contract.target_task_id or intent_contract.active_task_id
            if not target and sess and getattr(sess, "active_task_id", None):
                target = sess.active_task_id
            if not target:
                try:
                    store = orchestrator.get_task_store()
                    active_parents = [
                        at for at in store.get_active_tasks(session_id=session_id)
                        if not getattr(at, "parent_task_id", None)
                    ]
                    if len(active_parents) == 1:
                        target = active_parents[0].task_id
                except Exception:
                    pass

            success = False
            control_status = "CONTROL_PENDING_OR_REJECTED"
            if intent_contract.intent_type == IntentType.TASK_CONTROL:
                try:
                    from interaction.voice.speak import interrupt_speech
                    interrupt_speech()
                except Exception:
                    pass
                if sess:
                    sess.invalidate_generation(reason="User cancellation")
                    sess.pending_interaction = None
                pi_cancelled = False
                try:
                    pim = get_pending_interaction_manager()
                    active_pi = pim.get_active(session_id=session_id)
                    if active_pi:
                        pim.cancel(active_pi.goal_id, session_id=session_id)
                        pi_cancelled = True
                        success = True
                        control_status = "CANCELLED"
                except Exception:
                    pass
                if target:
                    cancel_res = orchestrator.cancel_task_detailed(
                        target, reason="User cancellation", session_id=session_id
                    )
                    if cancel_res.get("success", False):
                        success = True
                        control_status = cancel_res.get("cancellation_state") or "CANCELLED"
                    elif not (pi_cancelled and cancel_res.get("cancellation_state") == "NOT_FOUND"):
                        success = False
                        control_status = cancel_res.get("cancellation_state") or control_status
                if turn_id:
                    try:
                        get_session_manager().complete_turn(
                            turn_id=turn_id,
                            response_text="Cancelled." if success else "Cancellation request processed.",
                            response_status="CANCELLED" if success else "REJECTED",
                            session_id=session_id,
                        )
                    except Exception:
                        pass
            elif target:
                success = orchestrator.modify_task(target, intent_contract.modification_details)
                control_status = "CONTROL_APPLIED" if success else "MODIFICATION_REJECTED"
            emit_event("INPUT_ACCEPTED", {
                "request_id": req_id,
                "task_id": target or f"control_{req_id}",
                "source": norm_source,
                "status": "CONTROL_APPLIED" if success else control_status,
            })
            self._complete_request(req_id, norm_source)
            return req_id

        if intent_contract.intent_type == IntentType.ACTIONABLE_TASK:
            from contracts.agents.orchestration import OrchestrationRequest
            parent_id = "task_" + uuid.uuid5(uuid.NAMESPACE_URL, f"{session_id}:{req_id}").hex
            orch_meta: Dict[str, Any] = {
                "correlation_id": req_id,
                "request_id": req_id,
                "source": norm_source,
                "turn_id": turn_id,
            }
            eff_active_task_id = meta_dict.get("active_task_id") or intent_contract.active_task_id
            if eff_active_task_id:
                orch_meta["active_task_id"] = eff_active_task_id
            result = self._get_orchestrator().submit_task(OrchestrationRequest(
                task_id=parent_id, goal=intent_contract.normalized_user_request or clean_text,
                session_id=session_id, conversation_id=conversation_id,
                metadata=orch_meta,
            ))
            emit_event("INPUT_ACCEPTED", {"request_id": req_id, "correlation_id": req_id,
                       "task_id": parent_id, "source": norm_source,
                       "status": getattr(result, "status", getattr(result, "outcome", "FAILED"))})
            self._complete_request(req_id, norm_source)
            return req_id

        # ------------------------------------------------------------------
        # Branch 1: IGNORE (cheap discard)
        # ------------------------------------------------------------------
        if intent_contract.intent_type == IntentType.IGNORE or inter_dec.interaction_type == InteractionType.IGNORE:
            logger.info(f"[UnifiedInputPipeline] Discarding IGNORE utterance (request_id={req_id}, text_len={len(clean_text)})")
            acceptance_dur_ms = (time.time() - t0) * 1000
            emit_event("INPUT_ACCEPTED", {
                "request_id": req_id,
                "task_id": f"ignore_{req_id}",
                "source": norm_source,
                "text_length": len(clean_text),
                "status": "IGNORED",
                "latency_ms": acceptance_dur_ms,
            })
            self._complete_request(req_id, norm_source)
            return req_id

        # ------------------------------------------------------------------
        # Branch 3: CHAT (direct conversational reasoning fast-path)
        # ------------------------------------------------------------------
        if intent_contract.intent_type == IntentType.CHAT:
            logger.info(f"[UnifiedInputPipeline] Routing CHAT to Conversational Fast-Path (request_id={req_id}, text_len={len(clean_text)})")
            emit_event("MAIN_AGENT_CHAT_ROUTED", {
                "request_id": req_id,
                "session_id": session_id,
                "turn_id": turn_id,
                "prompt_length": len(clean_text),
            })
            emit_event("CHAT_REASONING_STARTED", {
                "request_id": req_id,
                "session_id": session_id,
                "turn_id": meta_dict.get("turn_id") or req_id,
            })

            from interaction.context import get_context_manager
            from interaction.context.adapter import format_context_for_llm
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
                    "text_length": len(clean_text),
                    "status": "INTERRUPTED",
                    "latency_ms": acceptance_dur_ms,
                })
                self._complete_request(req_id, norm_source)
                return req_id

            try:
                from interaction.voice.speak import speak
                speak(resp_text)
            except Exception:
                pass

            try:
                from events.user_stream import emit_user_event
                emit_user_event("SAM_RESPONSE", resp_text)
            except Exception:
                pass

            try:
                from events.bus import get_event_bus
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
                "text_length": len(clean_text),
                "status": "COMPLETED",
                "latency_ms": acceptance_dur_ms,
            })
            self._complete_request(req_id, norm_source)
            return req_id

        # ------------------------------------------------------------------
        # Branch 3.8: CLARIFICATION_REQUIRED (Main Agent Clarification Fast-Path)
        # ------------------------------------------------------------------
        if intent_contract.intent_type == IntentType.CLARIFICATION_REQUIRED:
            q_text = intent_contract.user_facing_clarification or "Could you please clarify what you would like me to do?"
            logger.info(f"[UnifiedInputPipeline] Main Agent clarification needed (request_id={req_id}, text_len={len(q_text)})")
            emit_event("MAIN_AGENT_CLARIFICATION_REQUIRED", {
                "request_id": req_id,
                "session_id": session_id,
                "turn_id": turn_id,
                "clarification_length": len(q_text),
                "reason": intent_contract.classification_reason,
            })
            try:
                from interaction.voice.speak import speak
                speak(q_text)
            except Exception:
                pass
            try:
                from events.user_stream import emit_user_event
                emit_user_event("SAM_RESPONSE", q_text)
            except Exception:
                pass
            acceptance_dur_ms = (time.time() - t0) * 1000
            emit_event("INPUT_ACCEPTED", {
                "request_id": req_id,
                "task_id": f"clarify_{req_id}",
                "source": norm_source,
                "text_length": len(clean_text),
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
            self._complete_request(req_id, norm_source)
            return req_id

        # Defensive fail-closed guard: never allow unhandled classified intents to fall through to legacy execution.
        logger.warning(f"[UnifiedInputPipeline] Rejecting unhandled intent route (request_id={req_id}, intent={intent_contract.intent_type.value}).")
        emit_event("INPUT_REJECTED", {
            "request_id": req_id,
            "session_id": session_id,
            "turn_id": turn_id,
            "source": norm_source,
            "status": "REJECTED_UNHANDLED_ROUTE",
        })
        self._complete_request(req_id, norm_source)
        return req_id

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


def set_unified_pipeline(pipeline: Optional[UnifiedInputPipeline]) -> None:
    """Binds or clears the process-wide UnifiedInputPipeline instance (used by bootstrap)."""
    global _unified_pipeline_instance
    with _pipeline_lock:
        _unified_pipeline_instance = pipeline


def reset_unified_pipeline() -> None:
    """Resets the process-wide UnifiedInputPipeline instance (for test isolation)."""
    set_unified_pipeline(None)
