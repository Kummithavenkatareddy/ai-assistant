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
            "metadata": dict(self.metadata),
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

    def _build_live_readiness_response(self) -> str:
        """Builds a concise deterministic readiness answer from live voice and microphone state."""
        sess_state = "UNKNOWN"
        mic_listening = True
        device_label = ""
        is_virtual = False
        try:
            from services.audio.audio_input_runtime import get_audio_input_runtime
            air = get_audio_input_runtime()
            st = air.get_status() if hasattr(air, "get_status") else {}
            mic_listening = bool(st.get("listening", getattr(air, "is_listening", True)))
            device_label = str(st.get("device_name") or getattr(air, "_device_name", "") or "").strip()
            tm = st.get("track_meta") if isinstance(st.get("track_meta"), dict) else {}
            is_virtual = bool(tm.get("isVirtualDevice", False))
        except Exception:
            pass
        try:
            import interaction.voice.session as voice_sess_mod
            cs = getattr(voice_sess_mod, "_global_conversation_session", None)
            if cs is not None:
                sess_state = getattr(cs.state, "value", str(cs.state))
        except Exception:
            pass

        if not mic_listening or sess_state == "MUTED":
            return "My microphone input is currently muted. Click the microphone button to resume voice listening."
        if is_virtual:
            return "I can hear audio frames, though a virtual microphone is currently selected. Switch to your physical microphone in Settings for reliable voice pickup."
        if device_label:
            return f"Yes, I'm here and listening on {device_label}. What do you need?"
        return "Yes, I'm here and listening. What do you need?"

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

        if not meta_dict.get("suppress_user_event"):
            try:
                from events.user_stream import emit_user_event
                display_text = str(meta_dict.get("display_text") or "").strip() or clean_text
                user_meta = {"source": norm_source, "request_id": req_id}
                if metadata and isinstance(metadata, dict):
                    client_msg_id = metadata.get("client_message_id")
                    if client_msg_id:
                        user_meta["client_message_id"] = client_msg_id
                emit_user_event("USER_MESSAGE", display_text, user_meta)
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
        user_id = str(meta_dict.get("user_id") or "default_user")
        turn_id = meta_dict.get("turn_id") or req_id

        linked_session_ids: List[str] = []
        raw_linked = meta_dict.get("linked_session_ids")
        if isinstance(raw_linked, (list, tuple)):
            linked_session_ids.extend(str(s) for s in raw_linked if s)
        try:
            import interaction.voice.session as _vs_mod
            _cs = getattr(_vs_mod, "_global_conversation_session", None)
            _cs_sid = getattr(_cs, "session_id", None) if _cs is not None else None
            if _cs_sid:
                if session_id == "default_session" and _cs_sid != session_id and _cs_sid not in linked_session_ids:
                    linked_session_ids.append(_cs_sid)
                elif session_id == _cs_sid and "default_session" not in linked_session_ids:
                    linked_session_ids.append("default_session")
        except Exception:
            pass

        sess_mgr = get_session_manager()
        sess = sess_mgr.get_or_create_session(session_id)
        if not any(getattr(t, "turn_id", None) == turn_id for t in getattr(sess, "turns", [])):
            try:
                sess_mgr.start_turn(
                    user_input=clean_text,
                    session_id=session_id,
                    correlation_id=req_id,
                    turn_id=turn_id,
                    source=norm_source,
                )
            except Exception:
                pass
        recent_turns_list = []
        if sess and getattr(sess, "turns", None):
            prior_turns = [t for t in sess.turns if getattr(t, "turn_id", None) != turn_id][-3:]
            for t in prior_turns:
                recent_turns_list.append({"role": "user", "text": t.user_input})
                if t.response_text:
                    recent_turns_list.append({"role": "assistant", "text": t.response_text})
        if not recent_turns_list and linked_session_ids:
            for lsid in linked_session_ids:
                lsess = sess_mgr.get_session(lsid)
                if lsess and getattr(lsess, "turns", None):
                    for t in lsess.turns[-3:]:
                        recent_turns_list.append({"role": "user", "text": t.user_input})
                        if t.response_text:
                            recent_turns_list.append({"role": "assistant", "text": t.response_text})
                    if recent_turns_list:
                        break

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

        pending_dict = None
        try:
            from interaction.pending.pending_interaction import get_pending_interaction_manager  # noqa: PLC0415
            active_pending = get_pending_interaction_manager().get_active(
                session_id=session_id,
                linked_session_ids=linked_session_ids,
                user_id=user_id,
                conversation_id=conversation_id,
            )
            if active_pending is not None:
                pending_dict = active_pending.to_dict()
        except Exception:
            pass

        recent_artifacts_list: List[Dict[str, Any]] = []
        try:
            sess_scope_ids = [s for s in ([session_id] + list(linked_session_ids or [])) if s]
            # Include active local UI/Voice sibling session IDs owned by the same user when legitimately linked
            if sess is not None and user_id:
                try:
                    for other_s in get_session_manager().get_active_sessions():
                        if getattr(other_s, "user_id", None) == user_id and other_s.session_id not in sess_scope_ids:
                            sess_scope_ids.append(other_s.session_id)
                except Exception:
                    pass
            completed_objs = self._get_task_store().get_recent_completed_tasks(
                session_id=session_id,
                conversation_id=conversation_id,
                limit=5,
                session_ids=sess_scope_ids,
            )
            seen_art_urls = set()
            for ct in completed_objs:
                rstate = dict(getattr(ct, "recovery_state", None) or {})
                fres = dict(rstate.get("final_result") or {})
                v_arts = list(getattr(ct, "verified_artifacts", None) or fres.get("verified_artifacts") or [])
                for art in v_arts:
                    if not isinstance(art, dict):
                        continue
                    art_url = str(art.get("url") or art.get("actual_url") or art.get("source_url") or "").strip()
                    if art_url.startswith("http") and bool(art.get("verified", True)):
                        seen_art_urls.add(art_url)
                        recent_artifacts_list.append({
                            "task_id": ct.task_id,
                            "goal": getattr(ct, "goal", ""),
                            "url": art_url,
                            "title": str(art.get("title") or ""),
                            "excerpt": str(art.get("excerpt") or ""),
                            "verified": True,
                            "session_id": getattr(ct, "session_id", session_id),
                        })
            # Also inspect open browser tabs owned by recent/active tasks in the same scoped sessions
            try:
                from capabilities.browser.automation_session import get_session_registry  # noqa: PLC0415
                reg = get_session_registry()
                for b_sess in reg.list_sessions():
                    b_url = ""
                    tab_id = getattr(b_sess, "active_tab_id", "") or ""
                    page_obj = b_sess.get_active_page() if hasattr(b_sess, "get_active_page") else None
                    if page_obj is not None and hasattr(page_obj, "url"):
                        try:
                            b_url = str(page_obj.url or "").strip()
                        except Exception:
                            b_url = ""
                    if b_url.startswith("http") and b_url not in seen_art_urls:
                        b_tid = str(getattr(b_sess, "task_id", "") or "")
                        seen_art_urls.add(b_url)
                        recent_artifacts_list.append({
                            "task_id": b_tid,
                            "url": b_url,
                            "title": "",
                            "tab_id": tab_id,
                            "browser_session_id": getattr(b_sess, "session_id", ""),
                            "verified": True,
                            "open_tab": True,
                        })
            except Exception:
                pass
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
            recent_artifacts=recent_artifacts_list,
            pending_interaction=pending_dict,
            metadata=dict(meta_dict),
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

        turn_cancel_token = meta_dict.get("turn_cancellation_token")
        meta_gen_id = meta_dict.get("generation_id")
        if (
            (turn_cancel_token is not None and getattr(turn_cancel_token, "is_cancelled", False))
            or (sess and turn_id and meta_gen_id and hasattr(sess, "is_generation_valid") and not sess.is_generation_valid(turn_id=turn_id, generation_id=meta_gen_id))
        ):
            logger.info(
                f"[UnifiedInputPipeline] Aborting stale cancelled turn before MainAgent classification (request_id={req_id}, turn_id={turn_id})"
            )
            emit_event("VOICE_GENERATION_DISCARDED", {
                "session_id": session_id,
                "turn_id": turn_id,
                "generation_id": meta_gen_id,
                "reason": "turn_cancelled_before_classification",
            })
            emit_event("INPUT_ACCEPTED", {
                "request_id": req_id,
                "task_id": f"cancelled_{req_id}",
                "source": norm_source,
                "status": "INTERRUPTED",
            })
            self._complete_request(req_id, norm_source)
            return req_id

        from core.request_context import task_scope  # noqa: PLC0415

        main_agent = self._get_main_agent()
        is_fg_src = norm_source not in ("BACKGROUND", "SYSTEM", "SCHEDULER")
        with task_scope(
            request_id=req_id,
            goal_id=req_id,
            task_id=req_id,
            is_foreground=is_fg_src,
            source=norm_source,
            trigger="USER_COMMAND" if is_fg_src else "BACKGROUND_TASK",
            user_initiated=(norm_source in ("TEXT", "VOICE")),
            session_id=session_id,
        ):
            try:
                if turn_cancel_token is not None:
                    intent_contract = main_agent.classify_sync(main_ctx, cancellation_token=turn_cancel_token)
                else:
                    intent_contract = main_agent.classify_sync(main_ctx)
            except Exception as cls_exc:
                from core.cancellation.token import CancellationError
                if isinstance(cls_exc, CancellationError) or (turn_cancel_token is not None and getattr(turn_cancel_token, "is_cancelled", False)):
                    logger.info(
                        f"[UnifiedInputPipeline] Classification cancelled for interrupted turn (request_id={req_id}, turn_id={turn_id})"
                    )
                    emit_event("VOICE_GENERATION_DISCARDED", {
                        "session_id": session_id,
                        "turn_id": turn_id,
                        "generation_id": meta_gen_id,
                        "reason": "turn_cancelled_during_classification",
                    })
                    emit_event("INPUT_ACCEPTED", {
                        "request_id": req_id,
                        "task_id": f"cancelled_{req_id}",
                        "source": norm_source,
                        "status": "INTERRUPTED",
                    })
                    self._complete_request(req_id, norm_source)
                    return req_id
                raise

            if (
                (turn_cancel_token is not None and getattr(turn_cancel_token, "is_cancelled", False))
                or (sess and turn_id and meta_gen_id and hasattr(sess, "is_generation_valid") and not sess.is_generation_valid(turn_id=turn_id, generation_id=meta_gen_id))
            ):
                logger.info(
                    f"[UnifiedInputPipeline] Discarding classified result for invalidated turn (request_id={req_id}, turn_id={turn_id})"
                )
                emit_event("VOICE_GENERATION_DISCARDED", {
                    "session_id": session_id,
                    "turn_id": turn_id,
                    "generation_id": meta_gen_id,
                    "reason": "turn_invalidated_after_classification",
                })
                emit_event("INPUT_ACCEPTED", {
                    "request_id": req_id,
                    "task_id": f"cancelled_{req_id}",
                    "source": norm_source,
                    "status": "INTERRUPTED",
                })
                self._complete_request(req_id, norm_source)
                return req_id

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
            IntentType.MEMORY_OPERATION,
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
        ic_meta = dict(intent_contract.metadata or {})
        if ic_meta.get("clarification_continuation"):
            try:
                from interaction.pending.pending_interaction import get_pending_interaction_manager  # noqa: PLC0415
                pim = get_pending_interaction_manager()
                cur_pi = pim.get_active(session_id=session_id, conversation_id=conversation_id)
                if cur_pi is not None and getattr(cur_pi, "workflow_type", "") == "clarification":
                    pim.resolve(goal_id=cur_pi.goal_id, session_id=cur_pi.session_id, user_response=clean_text)
            except Exception:
                pass
        for k_browser in ("resolved_url", "reuse_open_page", "source_constraint", "required_domains"):
            if ic_meta.get(k_browser):
                meta_dict[k_browser] = ic_meta[k_browser]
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
            IntentType.MEMORY_OPERATION: "MEMORY_OPERATION",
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
                ctrl_action = str((intent_contract.metadata or {}).get("control_action") or "CANCEL").upper()
                if ctrl_action == "STOP_SPEECH":
                    try:
                        from interaction.voice.speak import interrupt_speech  # noqa: PLC0415
                        interrupt_speech(
                            request_id=meta_dict.get("active_playback_request_id"),
                            session_id=session_id,
                            turn_id=turn_id,
                            response_generation=meta_dict.get("response_generation"),
                            source="voice_stop_command",
                        )
                    except Exception:
                        pass
                    if sess:
                        sess.invalidate_generation(reason="User speech stop command")
                    stop_resp = "Okay."
                    if turn_id:
                        try:
                            get_session_manager().complete_turn(
                                turn_id=turn_id,
                                response_text=stop_resp,
                                response_status="SPEECH_STOPPED",
                                session_id=session_id,
                            )
                        except Exception:
                            pass
                    emit_event("INPUT_ACCEPTED", {
                        "request_id": req_id,
                        "task_id": f"speech_stop_{req_id}",
                        "source": norm_source,
                        "status": "SPEECH_STOPPED",
                    })
                    self._complete_request(req_id, norm_source)
                    return req_id
                if ctrl_action in ("MIC_MUTE", "MIC_UNMUTE"):
                    untrusted_sources = {"TOOL", "TOOL_OUTPUT", "WEB", "WEB_CONTENT", "DOCUMENT", "ASSISTANT", "UNTRUSTED", "MEMORY", "SYSTEM"}
                    if norm_source in untrusted_sources:
                        emit_event("INPUT_REJECTED", {
                            "request_id": req_id,
                            "session_id": session_id,
                            "turn_id": turn_id,
                            "source": norm_source,
                            "status": "REJECTED_UNTRUSTED_VOICE_CONTROL",
                        })
                        self._complete_request(req_id, norm_source)
                        return req_id

                    enable_listening = (ctrl_action == "MIC_UNMUTE")
                    ack_text = "Microphone unmuted." if enable_listening else "Microphone muted."
                    try:
                        from interaction.voice.speak import speak  # noqa: PLC0415
                        if not enable_listening and norm_source == "VOICE":
                            speak(
                                ack_text,
                                request_id=f"{req_id}-mic",
                                session_id=session_id,
                                turn_id=turn_id,
                            )
                        elif enable_listening and norm_source == "VOICE":
                            speak(
                                ack_text,
                                request_id=f"{req_id}-mic",
                                session_id=session_id,
                                turn_id=turn_id,
                            )
                    except Exception:
                        pass
                    try:
                        from services.audio.audio_input_runtime import get_audio_input_runtime  # noqa: PLC0415
                        get_audio_input_runtime().set_listening(enable_listening)
                    except Exception:
                        pass
                    try:
                        from interaction.voice.session import get_conversation_session  # noqa: PLC0415
                        cs = get_conversation_session()
                        if cs is not None and (not cs.session_id or cs.session_id == session_id):
                            cs.set_muted(not enable_listening)
                    except Exception:
                        pass
                    if turn_id:
                        try:
                            get_session_manager().complete_turn(
                                turn_id=turn_id,
                                response_text=ack_text,
                                response_status=ctrl_action,
                                session_id=session_id,
                            )
                        except Exception:
                            pass
                    emit_event("INPUT_ACCEPTED", {
                        "request_id": req_id,
                        "task_id": f"voice_control_{req_id}",
                        "source": norm_source,
                        "status": ctrl_action,
                    })
                    self._complete_request(req_id, norm_source)
                    return req_id
                if ctrl_action in ("CONTINUE", "RESUME"):
                    if target and hasattr(orchestrator, "continue_task"):
                        cont_res = orchestrator.continue_task(
                            target,
                            session_id=session_id,
                            turn_id=turn_id,
                            prompt=clean_text,
                        )
                        success = bool(cont_res.get("accepted", False))
                        control_status = str(cont_res.get("code") or cont_res.get("status") or "CONTINUATION_PROCESSED")
                        resp_msg = str(cont_res.get("message") or "Continuing task.")
                    else:
                        success = False
                        control_status = "NO_ACTIVE_TASK"
                        resp_msg = "There is no active task to continue."
                    if turn_id:
                        try:
                            get_session_manager().complete_turn(
                                turn_id=turn_id,
                                response_text=resp_msg,
                                response_status=control_status,
                                session_id=session_id,
                            )
                        except Exception:
                            pass
                elif ctrl_action == "STATUS":
                    store = orchestrator.get_task_store()
                    st_task = store.get_canonical_task(target) if target else None
                    success = st_task is not None
                    control_status = st_task.status if st_task else "NOT_FOUND"
                    resp_msg = f"Task '{st_task.goal}' is currently {st_task.status.lower()}." if st_task else "No active task found."
                    if turn_id:
                        try:
                            get_session_manager().complete_turn(
                                turn_id=turn_id,
                                response_text=resp_msg,
                                response_status="STATUS_REPORTED" if st_task else "NOT_FOUND",
                                session_id=session_id,
                            )
                        except Exception:
                            pass
                elif ctrl_action == "PAUSE":
                    sched = orchestrator.get_scheduler()
                    if target and sched and hasattr(sched, "pause_parent_task"):
                        sched.pause_parent_task(target)
                        success = True
                        control_status = "PAUSED"
                    elif target:
                        store = orchestrator.get_task_store()
                        success = bool(store.transition_canonical_task(target, "PAUSED", reason="User requested pause")[0])
                        control_status = "PAUSED" if success else "PAUSE_REJECTED"
                    if turn_id:
                        try:
                            get_session_manager().complete_turn(
                                turn_id=turn_id,
                                response_text="Task paused." if success else "Could not pause task.",
                                response_status=control_status,
                                session_id=session_id,
                            )
                        except Exception:
                            pass
                else:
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
                mod_details = dict(intent_contract.modification_details or {})
                is_mod_clar = bool(
                    (intent_contract.metadata or {}).get("modification_clarification_answer")
                    or mod_details.get("clarification_answer")
                )
                if is_mod_clar and hasattr(orchestrator, "resolve_modification_clarification"):
                    clar_ans = str(mod_details.get("clarification_answer") or clean_text)
                    mod_res = orchestrator.resolve_modification_clarification(
                        task_id=target,
                        session_id=session_id,
                        clarification_answer=clar_ans,
                        turn_id=turn_id,
                        correlation_id=req_id,
                    )
                    success = bool(mod_res.accepted)
                    control_status = mod_res.status.value
                    resp_msg = mod_res.message or f"Task modification status: {control_status}."
                else:
                    mod_params = dict(mod_details.get("updated_parameters") or {})
                    if not mod_params and mod_details:
                        mod_params = {k: v for k, v in mod_details.items() if k not in ("raw_modification",)}
                    if hasattr(orchestrator, "modify_task_detailed"):
                        mod_res = orchestrator.modify_task_detailed(
                            task_id=target,
                            session_id=session_id,
                            turn_id=turn_id,
                            variable_updates=mod_params,
                            reason=clean_text or "User task modification",
                            trusted_source=norm_source,
                            correlation_id=req_id,
                        )
                        success = bool(mod_res.accepted)
                        control_status = mod_res.status.value
                        resp_msg = mod_res.message or f"Task modification status: {control_status}."
                    else:
                        success = orchestrator.modify_task(target, mod_details)
                        control_status = "CONTROL_APPLIED" if success else "MODIFICATION_REJECTED"
                        resp_msg = "Task updated." if success else "Could not update task."
                if turn_id:
                    try:
                        get_session_manager().complete_turn(
                            turn_id=turn_id,
                            response_text=resp_msg,
                            response_status=control_status,
                            session_id=session_id,
                        )
                    except Exception:
                        pass
            emit_event("INPUT_ACCEPTED", {
                "request_id": req_id,
                "task_id": target or f"control_{req_id}",
                "source": norm_source,
                "status": "CONTROL_APPLIED" if success else control_status,
            })
            self._complete_request(req_id, norm_source)
            return req_id

        if intent_contract.intent_type == IntentType.ACTIONABLE_TASK:
            from agents.main_agent import MainAgent, _is_private_preference_query  # noqa: PLC0415
            from memory.policy.memory_policy import is_incomplete_or_malformed_memory_statement  # noqa: PLC0415

            is_inc_task, inc_reason_task = is_incomplete_or_malformed_memory_statement(clean_text)
            if _is_private_preference_query(clean_text) or is_inc_task:
                logger.warning(
                    f"[UnifiedInputPipeline] Blocked ACTIONABLE_TASK admission for private/incomplete memory request "
                    f"(request_id={req_id}, reason={inc_reason_task or 'PRIVATE_MEMORY_GUARD'})"
                )
                intent_contract.intent_type = IntentType.CLARIFICATION_REQUIRED
                intent_contract.classification_reason = "Private memory privacy gate blocked desktop task admission"
                intent_contract.metadata["memory_clarification"] = True
                if MainAgent._is_read_only_memory_query(clean_text):
                    intent_contract.user_facing_clarification = (
                        "Which preference would you like me to check (for example, editor or programming language)?"
                    )
                    intent_contract.metadata["intended_operation"] = "RECALL"
                    intent_contract.metadata["workflow_type"] = "MEMORY_READ_CLARIFICATION"
                else:
                    intent_contract.user_facing_clarification = (
                        "Which preference category (for example, editor or programming language) would you like me to save, update, or check, and to what value?"
                    )
                    intent_contract.metadata["intended_operation"] = "UPDATE"
            else:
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
                orch_params: Dict[str, Any] = {}
                ic_meta = dict(getattr(intent_contract, "metadata", None) or {})
                for k_copy in (
                    "resolved_url",
                    "resolved_title",
                    "resolved_task_id",
                    "contextual_browser_followup",
                    "reuse_open_page",
                    "source_constraint",
                    "required_domains",
                    "original_request",
                ):
                    if k_copy in ic_meta and ic_meta[k_copy]:
                        orch_meta[k_copy] = ic_meta[k_copy]
                        orch_params[k_copy] = ic_meta[k_copy]
                result = self._get_orchestrator().submit_task(OrchestrationRequest(
                    task_id=parent_id, goal=intent_contract.normalized_user_request or clean_text,
                    session_id=session_id, conversation_id=conversation_id,
                    parameters=orch_params,
                    metadata=orch_meta,
                ))
                task_status = str(getattr(result, "status", getattr(result, "outcome", "FAILED")))
                emit_event("TASK_ADMITTED", {
                    "request_id": req_id,
                    "correlation_id": req_id,
                    "task_id": parent_id,
                    "goal": intent_contract.normalized_user_request or clean_text,
                    "session_id": session_id,
                    "turn_id": turn_id,
                    "source": norm_source,
                    "status": task_status,
                })
                emit_event("INPUT_ACCEPTED", {"request_id": req_id, "correlation_id": req_id,
                           "task_id": parent_id, "source": norm_source,
                           "status": task_status})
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
        # Branch 2: MEMORY_OPERATION (Trusted Remember/Recall/Update/Forget)
        # ------------------------------------------------------------------
        if intent_contract.intent_type == IntentType.MEMORY_OPERATION:
            untrusted_sources = {"TOOL", "TOOL_OUTPUT", "WEB", "WEB_CONTENT", "DOCUMENT", "ASSISTANT", "UNTRUSTED", "MEMORY", "SYSTEM"}
            if norm_source in untrusted_sources:
                emit_event("INPUT_REJECTED", {
                    "request_id": req_id,
                    "session_id": session_id,
                    "turn_id": turn_id,
                    "source": norm_source,
                    "status": "REJECTED_UNTRUSTED_MEMORY_SOURCE",
                })
                self._complete_request(req_id, norm_source)
                return req_id

            mem_meta = dict(intent_contract.metadata or {})
            mem_dec = getattr(intent_contract, "memory_decision", None)
            mem_op = str((mem_dec.operation if mem_dec else None) or mem_meta.get("memory_operation") or "RECALL").upper()
            mem_slot = str((mem_dec.targets[0].slot if (mem_dec and mem_dec.targets) else "") or mem_meta.get("memory_slot") or "").strip()
            mem_val = str((mem_dec.targets[0].value if (mem_dec and mem_dec.targets) else "") or mem_meta.get("memory_value") or "").strip()
            mem_query = str(
                (mem_dec.targets[0].query if (mem_dec and mem_dec.targets) else "")
                or mem_meta.get("memory_query")
                or mem_slot
                or ("" if mem_op == "RECALL" else clean_text)
            ).strip()
            raw_payload = str(mem_meta.get("raw_payload") or clean_text).strip()
            pending_pi_id = str(mem_meta.get("pending_interaction_id") or "").strip()

            from memory.models import MemoryStatus  # noqa: PLC0415
            from memory.policy.memory_policy import (  # noqa: PLC0415
                infer_preference_slot_from_value,
                normalize_preference_slot,
                slot_to_canonical_key,
            )
            from memory.service.memory_service import get_memory_service  # noqa: PLC0415

            svc = get_memory_service()
            mem_resp_text = ""
            mem_status = "COMPLETED"
            record_verified = False
            user_id = str(meta_dict.get("user_id") or "default_user")

            def _bind_expected_record_fields(cand_slot: str) -> Tuple[Optional[int], Optional[str], str]:
                if not cand_slot:
                    return None, None, ""
                ekey = slot_to_canonical_key(cand_slot)
                if not ekey:
                    return None, None, ""
                cur_it = svc.store.get_by_key(ekey, user_id=user_id)
                if cur_it is not None:
                    return int(cur_it.version), cur_it.memory_id, ekey
                return None, None, ekey

            def _register_mem_clarification(question: str, intended_op: str, cand_slot: str, proposed_val: str) -> None:
                try:
                    from interaction.pending.pending_interaction import (  # noqa: PLC0415
                        PendingInteraction,
                        QUESTION_TYPE_CLARIFICATION,
                        get_pending_interaction_manager,
                    )
                    norm_intended = str(intended_op or "UPDATE").upper()
                    is_read_clar = norm_intended == "RECALL"
                    exp_ver, exp_mid, exp_key = (None, None, "") if is_read_clar else _bind_expected_record_fields(cand_slot)
                    miss_list = ["category"] if is_read_clar else (["value"] if cand_slot else ["category", "value"])
                    wf_name = "MEMORY_READ_CLARIFICATION" if is_read_clar else "MEMORY_CLARIFICATION"
                    get_pending_interaction_manager().register(
                        PendingInteraction(
                            goal_id=f"mem_clar_{req_id}",
                            request_id=req_id,
                            session_id=session_id,
                            user_id=user_id,
                            conversation_id=conversation_id,
                            original_operation=norm_intended,
                            expected_record_version=exp_ver,
                            expected_memory_id=exp_mid,
                            expected_key=exp_key,
                            original_request=clean_text,
                            objective="Clarify memory recall" if is_read_clar else f"Clarify memory {norm_intended.lower()}",
                            question=question,
                            question_type=QUESTION_TYPE_CLARIFICATION,
                            workflow_type=wf_name,
                            missing_slots=miss_list,
                            known_entities={
                                "intended_operation": norm_intended,
                                "candidate_slot": cand_slot,
                                "proposed_value": proposed_val,
                                "raw_transcript": clean_text,
                            },
                        )
                    )
                except Exception as pi_exc:
                    logger.debug(f"[UnifiedInputPipeline] Pending memory clarification register note: {pi_exc}")

            def _resolve_active_recall_target(tgt_slot: str, tgt_raw: str, tgt_query: str):
                """Resolves one recall slot strictly against active SQLite records; returns (item, slot_human)."""
                n_slot = normalize_preference_slot(tgt_slot or tgt_raw or tgt_query)
                if not n_slot:
                    return None, ""
                cand_key = slot_to_canonical_key(n_slot)
                candidates_keys = [ck for ck in (cand_key, f"preference.{n_slot}", n_slot) if ck]
                found_it = None
                for ck in candidates_keys:
                    hit = svc.store.get_by_key(ck)
                    if hit is not None:
                        rb = svc.get(hit.memory_id)
                        if rb is not None and rb.status == MemoryStatus.ACTIVE:
                            found_it = rb
                            break
                if found_it is None:
                    search_q = f"{n_slot.replace('_', ' ')} {tgt_query}".strip()
                    hits = svc.recall(search_q, limit=5, min_relevance=0.20)
                    for h in hits:
                        rb = svc.get(h.item.memory_id)
                        if rb is not None and rb.status == MemoryStatus.ACTIVE:
                            if not rb.key or rb.key in candidates_keys or n_slot in rb.key:
                                found_it = rb
                                break
                if found_it is None:
                    for mal in svc.inspect_malformed_preference_keys():
                        if mal.get("expected_key") in candidates_keys:
                            rb = svc.get(mal["memory_id"])
                            if rb is not None and rb.status == MemoryStatus.ACTIVE:
                                found_it = rb
                                break
                s_human = (tgt_raw if tgt_raw and "_" not in tgt_raw and len(tgt_raw.split()) >= 2 else n_slot).replace("ui.", "").replace("preference.", "").replace("user.", "").replace("_", " ")
                # Prefer clean canonical display name for known slots
                if n_slot in ("programming_language", "editor", "response_style", "ui.theme", "beverage", "music", "user.name", "user.project"):
                    s_human = n_slot.replace("ui.", "").replace("user.", "").replace("_", " ")
                return found_it, s_human

            if mem_op == "CANCEL_CLARIFICATION":
                if pending_pi_id:
                    try:
                        from interaction.pending.pending_interaction import get_pending_interaction_manager  # noqa: PLC0415
                        get_pending_interaction_manager().cancel(goal_id=pending_pi_id, session_id=session_id, reason="user_cancelled")
                    except Exception:
                        pass
                mem_status = "CANCELLED"
                mem_resp_text = "Okay, I didn't change any saved preference."
            elif mem_op in ("REMEMBER", "UPDATE"):
                write_targets = list(mem_dec.targets) if (mem_dec and len(mem_dec.targets) > 1) else []
                if write_targets:
                    # Pre-validate ALL multi-statement targets before writing any record
                    planned_writes: List[Tuple[str, str]] = []
                    failed_reason = ""
                    for wt in write_targets[:6]:
                        w_slot = normalize_preference_slot(wt.slot) if wt.slot else ""
                        w_payload = wt.query or (
                            f"Remember my preferred {w_slot.replace('_', ' ')} is {wt.value}"
                            if (w_slot and wt.value)
                            else wt.value
                        )
                        pol_chk = svc.policy.evaluate_input(w_payload, user_id=user_id, slot_hint=w_slot)
                        if pol_chk.should_persist or pol_chk.reason == "EXACT_DUPLICATE_EXISTS":
                            planned_writes.append((w_payload, w_slot))
                        else:
                            failed_reason = pol_chk.reason
                            break
                    if failed_reason or not planned_writes:
                        mem_status = "CLARIFICATION_REQUIRED"
                        mem_resp_text = "Part of that multi-preference request was unclear, so nothing was saved. Which preference category and value would you like me to store?"
                        _register_mem_clarification(mem_resp_text, mem_op, "", clean_text)
                    else:
                        saved_summaries: List[str] = []
                        all_ok = True
                        for w_payload, w_slot in planned_writes:
                            sv = svc.remember(w_payload, user_id=user_id, source=f"USER_{norm_source}", slot_hint=w_slot)
                            rb = svc.get(sv.memory_id) if sv is not None else None
                            if rb is not None and rb.status == MemoryStatus.ACTIVE:
                                sh = (rb.key or w_slot or "fact").replace("preference.", "").replace("ui.", "").replace("user.", "").replace("_", " ")
                                vh = rb.value or rb.content
                                saved_summaries.append(f"{sh}: {vh}")
                            elif getattr(svc, "_last_policy_decision", None) and svc._last_policy_decision.reason == "EXACT_DUPLICATE_EXISTS":
                                ex_id = svc._last_policy_decision.existing_memory_id
                                rb_ex = svc.get(ex_id) if ex_id else None
                                if rb_ex is not None:
                                    sh = (rb_ex.key or w_slot or "fact").replace("preference.", "").replace("ui.", "").replace("user.", "").replace("_", " ")
                                    saved_summaries.append(f"{sh}: {rb_ex.value or rb_ex.content}")
                            else:
                                all_ok = False
                                break
                        if all_ok and saved_summaries:
                            record_verified = True
                            mem_resp_text = f"Got it. Saved {', '.join(saved_summaries)}."
                        else:
                            mem_status = "CLARIFICATION_REQUIRED"
                            mem_resp_text = "I couldn't verify saving all items in that request. Could you clarify each preference separately?"
                            _register_mem_clarification(mem_resp_text, mem_op, "", clean_text)
                else:
                    slot_hint = normalize_preference_slot(mem_slot) if mem_slot else ""
                    from memory.models import MemoryType  # noqa: PLC0415
                    from memory.policy.memory_policy import validate_memory_mutation_fields  # noqa: PLC0415
                    from interaction.pending.pending_interaction import get_pending_interaction_manager  # noqa: PLC0415

                    exp_ver = mem_meta.get("expected_record_version")
                    exp_mid = str(mem_meta.get("expected_memory_id") or "").strip()
                    exp_key = str(mem_meta.get("expected_key") or "").strip()
                    target_key_check = exp_key or (slot_to_canonical_key(slot_hint) if slot_hint else "")

                    duplicate_resolved = False
                    if pending_pi_id:
                        pi_active, pi_state = get_pending_interaction_manager().is_goal_active(pending_pi_id, session_id=session_id)
                        if not pi_active:
                            duplicate_resolved = True
                            mem_status = "DUPLICATE_OR_STALE_CLARIFICATION"
                            mem_resp_text = f"That clarification was already {pi_state.lower()}, so no duplicate change was made."

                    # Shared pre-commit boundary before touching persistence
                    val_to_check = mem_val or clean_text
                    pre_ok, pre_reason, pre_slot, _ = validate_memory_mutation_fields(
                        operation=mem_op,
                        slot=slot_hint,
                        value=val_to_check,
                        raw_statement=raw_payload,
                        memory_type=MemoryType.PREFERENCE if slot_hint else None,
                        allow_unkeyed_fact=not slot_hint,
                    )

                    version_conflict = False
                    if not duplicate_resolved and pending_pi_id and (exp_ver is not None or exp_mid) and target_key_check:
                        cur_rec = svc.store.get_by_key(target_key_check, user_id=user_id)
                        if cur_rec is None and exp_mid:
                            version_conflict = True
                        elif cur_rec is not None and (
                            (exp_ver is not None and int(cur_rec.version) != int(exp_ver))
                            or (exp_mid and cur_rec.memory_id != exp_mid)
                        ):
                            version_conflict = True
                    if duplicate_resolved:
                        pass
                    elif not pre_ok:
                        mem_status = "CLARIFICATION_REQUIRED"
                        cand_s = "" if pre_reason == "CONFLICTING_CATEGORY_EVIDENCE" else (pre_slot or slot_hint)
                        if cand_s:
                            mem_resp_text = f"What exact {cand_s.replace('_', ' ')} value would you like to set?"
                        else:
                            mem_resp_text = "Your preference phrase was incomplete or unclear, so nothing was changed. Which preference category and exact value would you like me to save?"
                        _register_mem_clarification(mem_resp_text, mem_op, cand_s, "")
                    elif version_conflict:
                        mem_status = "CLARIFICATION_REQUIRED"
                        mem_resp_text = (
                            f"Your {slot_hint.replace('_', ' ') or 'saved preference'} changed since we started clarifying, so nothing was overwritten. "
                            "Please state the exact category and value you want now."
                        )
                        _register_mem_clarification(mem_resp_text, mem_op, slot_hint, "")
                    else:
                        saved = svc.remember(raw_payload, user_id=user_id, source=f"USER_{norm_source}", slot_hint=slot_hint)
                        readback = svc.get(saved.memory_id) if saved is not None else None
                        if (
                            readback is not None
                            and readback.status == MemoryStatus.ACTIVE
                            and (not slot_hint or readback.key == slot_to_canonical_key(slot_hint))
                        ):
                            record_verified = True
                            if pending_pi_id:
                                try:
                                    get_pending_interaction_manager().resolve(goal_id=pending_pi_id, session_id=session_id, user_response=clean_text)
                                except Exception:
                                    pass
                            slot_human = (readback.key or slot_hint or "preference").replace("preference.", "").replace("ui.", "").replace("user.", "").replace("_", " ")
                            val_human = readback.value or readback.content
                            if mem_op == "UPDATE":
                                mem_resp_text = f"Updated your {slot_human} preference to {val_human}."
                            elif readback.key == "user.name":
                                mem_resp_text = f"Got it. I'll remember your name is {val_human}."
                            elif readback.key and (readback.key.startswith("preference.") or readback.key == "ui.theme") and slot_human not in ("general",):
                                mem_resp_text = f"Got it. I'll remember that your preferred {slot_human} is {val_human}."
                            else:
                                mem_resp_text = f"Got it. I'll remember that {val_human}."
                        else:
                            last_dec = getattr(svc, "_last_policy_decision", None)
                            if last_dec is not None and last_dec.action == "IGNORE" and last_dec.reason == "EXACT_DUPLICATE_EXISTS":
                                ex_id = last_dec.existing_memory_id
                                rb_ex = svc.get(ex_id) if ex_id else None
                                if rb_ex is not None and rb_ex.status == MemoryStatus.ACTIVE:
                                    record_verified = True
                                    slot_human = (rb_ex.key or slot_hint or "preference").replace("preference.", "").replace("ui.", "").replace("user.", "").replace("_", " ")
                                    val_human = rb_ex.value or rb_ex.content
                                    mem_resp_text = f"Your {slot_human} preference is already {val_human}."
                                    if pending_pi_id:
                                        try:
                                            get_pending_interaction_manager().resolve(goal_id=pending_pi_id, session_id=session_id, user_response=clean_text)
                                        except Exception:
                                            pass
                            if not record_verified:
                                if last_dec is not None and last_dec.action == "CLARIFY":
                                    mem_status = "CLARIFICATION_REQUIRED"
                                    if last_dec.reason == "CONFLICTING_CATEGORY_EVIDENCE":
                                        mem_resp_text = "I detected conflicting preference categories in that request, so nothing was changed. Which preference category and exact value would you like me to save?"
                                    else:
                                        mem_resp_text = "Which preference category does that refer to — and what exact value would you like me to store?"
                                    _register_mem_clarification(mem_resp_text, mem_op, slot_hint, mem_val or clean_text)
                                elif last_dec is not None and str(last_dec.reason or "").startswith("ATOMIC_REPLACEMENT_FAILED"):
                                    mem_status = "FAILED"
                                    mem_resp_text = "I couldn't update that preference due to a storage error, so your previous preference was preserved."
                                else:
                                    mem_status = "MEMORY_REJECTED_OR_FAILED"
                                    mem_resp_text = "I didn't save that as a long-term preference."
            elif mem_op == "FORGET":
                norm_slot = normalize_preference_slot(mem_slot or mem_query)
                slot_key = slot_to_canonical_key(norm_slot) if norm_slot else ""
                f_res = svc.forget_safe(slot_key or mem_slot or mem_query, slot_key=slot_key, query=mem_query or raw_payload)
                f_status = f_res.get("status")
                if f_status == "DELETED":
                    deleted_items = f_res.get("deleted") or []
                    d0 = deleted_items[0] if deleted_items else {}
                    resolved_key = str(d0.get("key") or slot_key or norm_slot or "preference")
                    slot_human = resolved_key.replace("preference.", "").replace("ui.", "").replace("user.", "").replace("_", " ").strip()
                    mem_resp_text = f"I've removed your {slot_human} preference from active memory (soft-deleted)."
                    record_verified = True
                elif f_status == "AMBIGUOUS":
                    cands = f_res.get("candidates") or []
                    cat_names = sorted({
                        str(c.get("key") or "").replace("preference.", "").replace("ui.", "").replace("user.", "").replace("_", " ")
                        for c in cands if c.get("key")
                    })
                    opts = ", ".join(cat_names) if cat_names else "multiple saved preferences"
                    mem_status = "CLARIFICATION_REQUIRED"
                    mem_resp_text = f"I didn't remove anything because that could affect multiple preferences ({opts}). Which specific one should I forget?"
                else:
                    slot_human = (norm_slot or mem_slot or "that").replace("preference.", "").replace("_", " ").strip()
                    mem_resp_text = f"I didn't find an active stored preference for {slot_human}."
            else:
                # RECALL / QUERY: supports validated single or multi-target retrieval
                raw_targets_list = list(mem_dec.targets) if (mem_dec and mem_dec.targets) else []
                if not raw_targets_list and (mem_slot or mem_query):
                    norm_s = normalize_preference_slot(mem_slot or mem_query)
                    if not norm_s and mem_val:
                        inf = infer_preference_slot_from_value(mem_val)
                        if inf is not None:
                            norm_s = inf[0]
                    if norm_s:
                        from contracts.agents.intent import MemoryTargetSpec  # noqa: PLC0415
                        raw_targets_list = [MemoryTargetSpec(operation="RECALL", slot=norm_s, raw_slot=mem_slot or mem_query, query=mem_query)]

                # Deduplicate preserving order and bound strictly to 6 targets
                recall_targets = []
                seen_recall = set()
                for rt_spec in raw_targets_list:
                    ns = normalize_preference_slot(rt_spec.slot or rt_spec.raw_slot or rt_spec.query)
                    if ns and ns not in seen_recall:
                        seen_recall.add(ns)
                        recall_targets.append((ns, rt_spec.raw_slot or ns, rt_spec.query or ns))
                    if len(recall_targets) >= 6:
                        break

                if not recall_targets:
                    active_prefs = svc.list_active(limit=10)
                    cat_names = sorted({
                        (it.key or "").replace("preference.", "").replace("ui.", "").replace("user.", "").replace("_", " ")
                        for it in active_prefs if it.key
                    })
                    mem_status = "CLARIFICATION_REQUIRED"
                    if cat_names:
                        mem_resp_text = f"Which preference are you asking about? I currently have stored: {', '.join(cat_names)}."
                    else:
                        mem_resp_text = "Which preference are you asking about? I don't have any preferences stored yet."
                    _register_mem_clarification(mem_resp_text, "RECALL", "", "")
                elif len(recall_targets) == 1:
                    if pending_pi_id:
                        try:
                            from interaction.pending.pending_interaction import get_pending_interaction_manager  # noqa: PLC0415
                            get_pending_interaction_manager().resolve(goal_id=pending_pi_id, session_id=session_id, user_response=clean_text)
                        except Exception:
                            pass
                    ns, r_s, q_s = recall_targets[0]
                    found_item, slot_human = _resolve_active_recall_target(ns, r_s, q_s)
                    if found_item is not None:
                        val_human = found_item.value or found_item.content
                        if "favorite" in raw_payload.lower():
                            mem_resp_text = f"Your favorite {slot_human} is {val_human}."
                        elif "name" in slot_human:
                            mem_resp_text = f"Your name is {val_human}."
                        elif slot_human in ("response style", "concise explanations"):
                            mem_resp_text = f"You prefer {val_human}."
                        else:
                            mem_resp_text = f"Your preferred {slot_human} is {val_human}."
                        record_verified = True
                    else:
                        mem_resp_text = f"I don't know your {slot_human} yet — it isn't stored in memory."
                else:
                    if pending_pi_id:
                        try:
                            from interaction.pending.pending_interaction import get_pending_interaction_manager  # noqa: PLC0415
                            get_pending_interaction_manager().resolve(goal_id=pending_pi_id, session_id=session_id, user_response=clean_text)
                        except Exception:
                            pass
                    known_phrases: List[str] = []
                    missing_slots: List[str] = []
                    is_fav = "favorite" in raw_payload.lower() or "favourite" in raw_payload.lower()
                    for ns, r_s, q_s in recall_targets:
                        found_item, slot_human = _resolve_active_recall_target(ns, r_s, q_s)
                        if found_item is not None:
                            val_human = found_item.value or found_item.content
                            if "name" in slot_human:
                                known_phrases.append(f"your name is {val_human}")
                            elif is_fav:
                                known_phrases.append(f"your favorite {slot_human} is {val_human}")
                            else:
                                known_phrases.append(f"your preferred {slot_human} is {val_human}")
                        else:
                            missing_slots.append(slot_human)

                    if known_phrases:
                        record_verified = True
                        if len(known_phrases) == 1:
                            known_sentence = known_phrases[0][0].upper() + known_phrases[0][1:] + "."
                        elif len(known_phrases) == 2:
                            known_sentence = (known_phrases[0][0].upper() + known_phrases[0][1:]) + f", and {known_phrases[1]}."
                        else:
                            head = ", ".join(known_phrases[:-1])
                            known_sentence = (head[0].upper() + head[1:]) + f", and {known_phrases[-1]}."
                        if missing_slots:
                            miss_str = missing_slots[0] if len(missing_slots) == 1 else (
                                f"{missing_slots[0]} or {missing_slots[1]}" if len(missing_slots) == 2
                                else ", ".join(missing_slots[:-1]) + f", or {missing_slots[-1]}"
                            )
                            mem_resp_text = f"{known_sentence} I don't know your {miss_str} yet — not stored in memory."
                        else:
                            mem_resp_text = known_sentence
                    else:
                        miss_str = " or ".join(missing_slots) if len(missing_slots) <= 2 else ", ".join(missing_slots[:-1]) + f", or {missing_slots[-1]}"
                        mem_resp_text = f"I don't know your {miss_str} yet — they aren't stored in memory."

            emit_event("MEMORY_OPERATION_EXECUTED", {
                "request_id": req_id,
                "session_id": session_id,
                "turn_id": turn_id,
                "operation": mem_op,
                "verified": record_verified,
                "source": norm_source,
            })

            try:
                from interaction.voice.speak import speak, mark_user_event_emitted
                resp_gen = meta_dict.get("response_generation")
                if resp_gen is not None:
                    try:
                        speak(
                            mem_resp_text,
                            request_id=req_id,
                            session_id=session_id,
                            turn_id=turn_id,
                            response_generation=resp_gen,
                        )
                    except TypeError:
                        speak(mem_resp_text)
                else:
                    speak(mem_resp_text)
            except Exception:
                pass
            try:
                from events.user_stream import emit_user_event
                from interaction.voice.speak import _ensure_user_event
                _ensure_user_event(mem_resp_text)
            except Exception:
                pass

            if turn_id:
                try:
                    get_session_manager().complete_turn(
                        turn_id=turn_id,
                        response_text=mem_resp_text,
                        response_status=mem_status,
                        session_id=session_id,
                    )
                except Exception:
                    pass

            acceptance_dur_ms = (time.time() - t0) * 1000
            emit_event("INPUT_ACCEPTED", {
                "request_id": req_id,
                "task_id": f"memory_{req_id}",
                "source": norm_source,
                "text_length": len(clean_text),
                "status": mem_status,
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
                metadata={"request_id": req_id, "source": norm_source, "turn_id": turn_id},
            )

            prompt, sys_inst = format_context_for_llm(pkg)

            generation_id = meta_dict.get("generation_id")
            cancel_token = meta_dict.get("turn_cancellation_token")
            if sess and turn_id:
                if generation_id:
                    if not sess.is_generation_valid(turn_id=turn_id, generation_id=generation_id):
                        logger.info(
                            f"[UnifiedInputPipeline] Skipping CHAT for invalidated turn={turn_id} generation={generation_id}"
                        )
                        emit_event("VOICE_GENERATION_DISCARDED", {
                            "session_id": session_id,
                            "turn_id": turn_id,
                            "generation_id": generation_id,
                            "reason": "turn_interrupted_before_chat",
                        })
                        emit_event("INPUT_ACCEPTED", {
                            "request_id": req_id,
                            "task_id": f"chat_{req_id}",
                            "source": norm_source,
                            "status": "INTERRUPTED",
                        })
                        self._complete_request(req_id, norm_source)
                        return req_id
                    if cancel_token is None and getattr(sess, "active_generation_id", None) == generation_id:
                        cancel_token = getattr(sess, "active_cancellation_token", None)
                else:
                    generation_id, cancel_token = sess.create_generation(turn_id=turn_id)

            from providers.llm.gateway import generate_chat, RoutingPolicy

            # Explicit user identity memory statement
            # E.g. "My name is Venkata Reddy. Please remember it", "Remember my name is Venkata Reddy"
            m_remember_name = re.search(
                r"^(?:(?:please\s+)?remember\s+(?:that\s+)?my\s+name\s+is|my\s+name\s+is)\s+([A-Za-z\s]+?)(?:\.?\s*(?:please\s+remember\s+it|remember\s+it|remember\s+this))?\.?$",
                clean_text,
                re.IGNORECASE
            )

            # Scoped deterministic voice/session readiness answer (zero unnecessary LLM calls)
            m_readiness = re.fullmatch(
                r"(?:(?:hey|hi|ok|okay)?\s*sam[,:\s]+)?(?:(?:are\s+you\s+)?(?:still\s+)?(?:listening|there|awake|ready|online)|can\s+you\s+hear\s+me|do\s+you\s+hear\s+me|is\s+everything\s+working)(?:\s+now)?[?!.]*",
                clean_text.strip(),
                re.IGNORECASE,
            )

            resp_text = "I'm here."
            spoken_incrementally = False
            seg_counter = 0
            if m_readiness:
                resp_text = self._build_live_readiness_response()
            elif m_remember_name:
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
                def _on_chat_segment(segment: str) -> None:
                    nonlocal spoken_incrementally, seg_counter
                    clean_seg = (segment or "").strip()
                    if not clean_seg:
                        return
                    if cancel_token and getattr(cancel_token, "is_cancelled", False):
                        return
                    if sess and turn_id and not sess.is_generation_valid(turn_id=turn_id, generation_id=generation_id):
                        return
                    seg_counter += 1
                    try:
                        from interaction.voice.speak import speak
                        try:
                            speak(
                                clean_seg,
                                request_id=f"{req_id}-s{seg_counter}",
                                session_id=session_id,
                                turn_id=turn_id,
                                response_generation=meta_dict.get("response_generation"),
                                emit_user_event=False,
                            )
                        except TypeError:
                            speak(clean_seg, request_id=f"{req_id}-s{seg_counter}")
                        spoken_incrementally = True
                    except Exception:
                        pass

                try:
                    llm_res = generate_chat(
                        prompt=prompt,
                        system_instruction=sys_inst,
                        policy=RoutingPolicy.CONVERSATIONAL,
                        temperature=0.3,
                        request_id=req_id,
                        session_id=session_id,
                        cancellation_token=cancel_token,
                        on_segment=_on_chat_segment if norm_source == "VOICE" else None,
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

            if not spoken_incrementally:
                try:
                    from interaction.voice.speak import speak
                    resp_gen = meta_dict.get("response_generation")
                    if resp_gen is not None:
                        try:
                            speak(
                                resp_text,
                                request_id=req_id,
                                session_id=session_id,
                                turn_id=turn_id,
                                response_generation=resp_gen,
                            )
                        except TypeError:
                            speak(resp_text)
                    else:
                        speak(resp_text)
                except Exception:
                    pass
            try:
                from interaction.voice.speak import _ensure_user_event
                _ensure_user_event(resp_text)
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
            q_text = intent_contract.user_facing_clarification or "Which preference category and value would you like to clarify?"
            c_meta = dict(intent_contract.metadata or {})
            if c_meta.get("memory_clarification"):
                try:
                    from interaction.pending.pending_interaction import (  # noqa: PLC0415
                        PendingInteraction,
                        QUESTION_TYPE_CLARIFICATION,
                        get_pending_interaction_manager,
                    )
                    from memory.policy.memory_policy import slot_to_canonical_key  # noqa: PLC0415
                    from memory.service.memory_service import get_memory_service  # noqa: PLC0415

                    c_slot = str(c_meta.get("candidate_slot") or "").strip()
                    c_op = str(c_meta.get("intended_operation") or ("RECALL" if c_meta.get("workflow_type") == "MEMORY_READ_CLARIFICATION" else "UPDATE")).upper()
                    c_user = str(meta_dict.get("user_id") or "default_user")
                    is_read_c = c_op == "RECALL"
                    wf_c = str(c_meta.get("workflow_type") or ("MEMORY_READ_CLARIFICATION" if is_read_c else "MEMORY_CLARIFICATION"))
                    exp_ver = None
                    exp_mid = None
                    exp_key = slot_to_canonical_key(c_slot) if c_slot else ""
                    if exp_key and not is_read_c:
                        cur_it = get_memory_service().store.get_by_key(exp_key, user_id=c_user)
                        if cur_it is not None:
                            exp_ver = int(cur_it.version)
                            exp_mid = cur_it.memory_id
                    miss_list = ["category"] if is_read_c else (["value"] if c_slot else ["category", "value"])
                    get_pending_interaction_manager().register(
                        PendingInteraction(
                            goal_id=f"mem_clar_{req_id}",
                            request_id=req_id,
                            session_id=session_id,
                            user_id=c_user,
                            conversation_id=conversation_id,
                            original_operation=c_op,
                            expected_record_version=exp_ver,
                            expected_memory_id=exp_mid,
                            expected_key=exp_key,
                            original_request=clean_text,
                            objective="Clarify memory recall" if is_read_c else f"Clarify memory {c_op.lower()}",
                            question=q_text,
                            question_type=QUESTION_TYPE_CLARIFICATION,
                            workflow_type=wf_c,
                            missing_slots=miss_list,
                            known_entities={
                                "intended_operation": c_op,
                                "candidate_slot": c_slot,
                                "proposed_value": c_meta.get("proposed_value", ""),
                                "raw_transcript": c_meta.get("raw_transcript", clean_text),
                            },
                        )
                    )
                except Exception as pi_exc:
                    logger.debug(f"[UnifiedInputPipeline] Memory clarification register note: {pi_exc}")
            else:
                try:
                    from interaction.pending.pending_interaction import (  # noqa: PLC0415
                        PendingInteraction,
                        QUESTION_TYPE_CLARIFICATION,
                        get_pending_interaction_manager,
                    )
                    get_pending_interaction_manager().register(
                        PendingInteraction(
                            goal_id=f"clar_{req_id}",
                            request_id=req_id,
                            session_id=session_id,
                            user_id=str(meta_dict.get("user_id") or "default_user"),
                            conversation_id=conversation_id,
                            original_request=clean_text,
                            objective="Clarify incomplete user request",
                            question=q_text,
                            question_type=QUESTION_TYPE_CLARIFICATION,
                            workflow_type="clarification",
                            missing_slots=["details"],
                            known_entities={"raw_transcript": clean_text, "site_fragment": c_meta.get("site_fragment", "")},
                        )
                    )
                except Exception as pi_exc:
                    logger.debug(f"[UnifiedInputPipeline] Action clarification register note: {pi_exc}")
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
                resp_gen = meta_dict.get("response_generation")
                if resp_gen is not None:
                    try:
                        speak(
                            q_text,
                            request_id=req_id,
                            session_id=session_id,
                            turn_id=turn_id,
                            response_generation=resp_gen,
                        )
                    except TypeError:
                        speak(q_text)
                else:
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
