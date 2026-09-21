"""
Command Controller for Sam Desktop UI.

Coordinates command ingestion (typed text and push-to-talk speech)
and sends them directly through the UnifiedInputPipeline.
"""

from typing import Optional, Dict, Any
from logs.logger import logger
from core.unified_input_pipeline import get_unified_pipeline
from ui.events.event_bus import get_ui_event_bus
from ui.events.events import EventType


class CommandController:
    """
    Submits user commands to the assistant via UnifiedInputPipeline.
    Ensures identical routing for text and transcribed voice commands.
    """

    def __init__(self):
        self._pipeline = get_unified_pipeline()
        self._event_bus = get_ui_event_bus()

    def submit_text_command(self, text: str, metadata: Optional[Dict[str, Any]] = None) -> str:
        clean_text = text.strip() if text else ""
        if not clean_text:
            return ""

        logger.info(f"[COMMAND_CONTROLLER] Submitting text command: \"{clean_text}\"")
        req_id = self._pipeline.submit(source="TEXT", text=clean_text, metadata=metadata)
        self._event_bus.publish(EventType.COMMAND_SUBMITTED.value, {
            "request_id": req_id,
            "text": clean_text,
            "source": "TEXT",
        })
        return req_id

    def cancel_current_action(self) -> None:
        """Interrupts speech and cancels active task."""
        from speech.speak import interrupt_speech
        interrupt_speech()
