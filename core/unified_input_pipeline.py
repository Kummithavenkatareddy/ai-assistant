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
        req_id = f"req_{uuid.uuid4().hex[:8]}"
        norm_source = source.upper().strip()

        logger.info(f"[REQUEST] User: {clean_text}")
        logger.debug(
            f"[INPUT]\n"
            f"request_id={req_id}\n"
            f"source={norm_source}\n"
            f"text=\"{clean_text}\""
        )

        if not clean_text:
            logger.warning(f"[UnifiedInputPipeline] Received empty input from source={norm_source}. Discarding.")
            return req_id

        try:
            from core.user_event_stream import emit_user_event
            emit_user_event("USER_MESSAGE", clean_text, {"source": norm_source, "request_id": req_id})
        except Exception:
            pass

        try:
            from core.proactive_engine import get_proactive_engine
            pe = get_proactive_engine()
            if pe:
                pe.has_user_interacted = True
        except Exception:
            pass

        # Interrupt check: If user says interrupt words ("stop", "cancel", "never mind"), cancel active speech immediately
        lower_t = clean_text.lower()
        if lower_t in ("stop", "cancel", "never mind", "abort", "quiet", "shut up", "be quiet"):
            logger.info(f"[TTS][INTERRUPT_REQUESTED] source=unified_input_pipeline reason=interrupt_word_{lower_t} caller_thread={threading.current_thread().name}")
            from speech.speak import interrupt_speech
            interrupt_speech()

        # Check for active pending clarification before creating a new task
        from core.pending_interaction import get_pending_interaction_manager
        pim = get_pending_interaction_manager()
        is_follow_up, pending, filled_slots = pim.try_resolve_follow_up(clean_text)
        if is_follow_up and pending:
            logger.info(
                f"[UnifiedInputPipeline] Follow-up input resolved pending interaction for goal_id={pending.goal_id}. "
                f"Resuming existing goal with filled_slots={filled_slots}."
            )
            from core.executive_agent import get_executive_agent
            agent = get_executive_agent()
            resumed = agent.resume_goal_with_clarification(
                goal_id=pending.goal_id,
                filled_slots=filled_slots,
                follow_up_text=clean_text
            )
            acceptance_dur_ms = (time.time() - t0) * 1000
            emit_event("INPUT_ACCEPTED", {
                "request_id": req_id,
                "task_id": pending.task_id or f"task_{pending.goal_id[:8]}",
                "goal_id": pending.goal_id,
                "source": norm_source,
                "text": clean_text,
                "status": "RESUMED",
                "latency_ms": acceptance_dur_ms
            })
            logger.info(f"[UnifiedInputPipeline] Resumed existing goal {pending.goal_id} in {acceptance_dur_ms:.1f}ms")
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
            return req_id

        # Mode LEGACY or SHADOW (or VOICE): Enqueue into legacy task scheduler
        task = self._scheduler.create_task(
            command=clean_text,
            source=norm_source,
            request_id=req_id,
            metadata=metadata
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
