import re
import threading
from typing import Optional
from logs.logger import logger
from interaction.voice.speak import interrupt_speech


INTERRUPT_PATTERNS = [
    r"^\b(stop|cancel|never\s*mind|abort|halt|quiet|shut\s*up|stop\s*talking|forget\t*it)\b",
    r"^\b(cancel\s*that|stop\s*it|stop\s*listening)\b"
]


class InterruptRouter:
    """
    Fast-path deterministic classifier and router for urgent user interrupts
    (e.g., 'stop', 'cancel that', 'never mind').
    """

    @staticmethod
    def is_interrupt(text: str) -> bool:
        if not text:
            return False
        clean = text.lower().strip().rstrip(".!?,")
        for pattern in INTERRUPT_PATTERNS:
            if re.search(pattern, clean):
                return True
        return False

    @staticmethod
    def handle_interrupt(
        text: str,
        source: str = "VOICE",
        session_id: Optional[str] = None,
        target_task_id: Optional[str] = None,
    ) -> bool:
        """
        Halts active TTS speech playback and invalidates conversational generation.
        Ordinary verbal interruption NEVER cancels background tasks automatically;
        an explicit target_task_id routes through the canonical Orchestrator.
        """
        logger.info(
            f"[InterruptRouter] INTERRUPT DETECTED from {source} (text_len={len(text or '')})"
        )

        # 1. Stop active TTS playback immediately
        try:
            logger.info(
                f"[TTS][INTERRUPT_REQUESTED] source=interrupt_router caller_thread={threading.current_thread().name}"
            )
            interrupt_speech()
            logger.info("[InterruptRouter] Active speech interrupted.")
        except Exception as e:
            logger.warning(f"[InterruptRouter] Failed to interrupt speech: {e}")

        # 2. Invalidate current conversational generation only (not background tasks)
        if session_id:
            try:
                from interaction.sessions.manager import get_session_manager
                sess = get_session_manager().get_session(session_id)
                if sess:
                    sess.invalidate_generation(reason="Speech interrupt")
            except Exception as e:
                logger.debug(f"[InterruptRouter] Generation invalidation notice: {e}")

        # 3. Only cancel an explicitly identified background task via canonical Orchestrator
        if target_task_id:
            try:
                from orchestration.orchestrator import get_orchestrator
                get_orchestrator().cancel_task(
                    target_task_id,
                    reason="Explicit interrupt task cancellation",
                    session_id=session_id,
                )
            except Exception as e:
                logger.warning(f"[InterruptRouter] Failed to cancel target task {target_task_id}: {e}")

        # 4. Emit IDLE state to UI
        try:
            from events.state import emit_event
            emit_event("IDLE")
        except Exception as e:
            logger.warning(f"[InterruptRouter] Failed to emit IDLE event: {e}")

        return True
