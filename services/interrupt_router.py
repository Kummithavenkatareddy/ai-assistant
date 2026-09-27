import re
from typing import Optional
from logs.logger import logger
from services.voice.speak import interrupt_speech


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
    def handle_interrupt(text: str, source: str = "VOICE") -> bool:
        """
        Executes immediate high-priority cancellation of active speech,
        reasoning, and goal execution.
        """
        logger.info(f"[InterruptRouter] INTERRUPT DETECTED from {source}: '{text}'")
        
        # 1. Stop active TTS playback immediately
        try:
            logger.info(f"[TTS][INTERRUPT_REQUESTED] source=interrupt_router reason=user_interrupt_{text.lower().strip()} caller_thread={threading.current_thread().name}")
            interrupt_speech()
            logger.info("[InterruptRouter] Active speech interrupted.")
        except Exception as e:
            logger.warning(f"[InterruptRouter] Failed to interrupt speech: {e}")

        # 2. Cancel active ExecutiveAgent goal if running
        try:
            from core.executive_agent import get_executive_agent
            agent = get_executive_agent()
            if hasattr(agent, "cancel_active_goal"):
                cancelled = agent.cancel_active_goal(reason=f"User interrupt: {text}")
                if cancelled:
                    logger.info("[InterruptRouter] Active goal cancelled.")
        except Exception as e:
            logger.warning(f"[InterruptRouter] Failed to cancel active goal: {e}")

        # 3. Emit IDLE state to UI
        try:
            from core.events import emit_event
            emit_event("IDLE")
        except Exception as e:
            logger.warning(f"[InterruptRouter] Failed to emit IDLE event: {e}")

        return True
