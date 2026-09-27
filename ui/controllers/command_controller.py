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

        meta = dict(metadata or {})
        source_id = meta.get("source", "TEXT_UI")
        meta["source"] = source_id

        logger.info(f"[COMMAND_CONTROLLER] Submitting text command: \"{clean_text}\" (source={source_id})")
        req_id = self._pipeline.submit(source="TEXT", text=clean_text, metadata=meta)
        self._event_bus.publish(EventType.COMMAND_SUBMITTED.value, {
            "request_id": req_id,
            "text": clean_text,
            "source": source_id,
            "metadata": meta,
        })
        return req_id

    def resolve_confirmation(self, confirmed: bool, data: Optional[Dict[str, Any]] = None) -> None:
        """Resolves pending user confirmation through the authoritative ConfirmationManager."""
        try:
            from core.confirmation_manager import get_confirmation_manager
            cm = get_confirmation_manager()
            conf_data = data or {}
            conf_id = conf_data.get("confirmation_id")
            outcome = "CONFIRMED" if confirmed else "REJECTED"
            logger.info(f"[COMMAND_CONTROLLER] Resolving confirmation id={conf_id} outcome={outcome}")
            cm.resolve_explicit(outcome, reason=f"UI_BUTTON_{outcome}")
        except Exception as exc:
            logger.error(f"[COMMAND_CONTROLLER] Error resolving confirmation: {exc}", exc_info=True)

    def cancel_current_action(self) -> None:
        """Interrupts speech and cancels active task."""
        from services.voice.speak import interrupt_speech
        interrupt_speech()
