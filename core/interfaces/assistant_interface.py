"""
Assistant Interface & Adapter for Sam.

Defines a clean, minimal contract for the presentation/runtime layer to interact
with the assistant backend without tightly coupling to AssistantManager internals.
"""

from abc import ABC, abstractmethod
from typing import Optional, Dict, Any
import numpy as np
from logs.logger import logger


class IAssistant(ABC):
    """Abstract interface contract for assistant interaction."""

    @abstractmethod
    def submit_text(self, text: str, metadata: Optional[Dict[str, Any]] = None) -> str:
        """Submit text command to assistant. Returns request_id."""
        pass

    @abstractmethod
    def submit_voice(self, audio: np.ndarray, metadata: Optional[Dict[str, Any]] = None) -> str:
        """Submit recorded audio to assistant. Returns request_id."""
        pass

    @abstractmethod
    def cancel_task(self, task_id: str) -> bool:
        """Cancel an ongoing task. Returns True if successfully requested."""
        pass

    @abstractmethod
    def get_state(self) -> Dict[str, Any]:
        """Returns current assistant state and metrics."""
        pass


class AssistantAdapter(IAssistant):
    """
    Adapter implementing IAssistant by delegating directly to the existing
    AssistantManager and UnifiedInputPipeline. Does NOT duplicate any logic.
    """

    def __init__(self, assistant_manager=None):
        if assistant_manager is None:
            from services.assistant_manager import assistant
            self._assistant = assistant
        else:
            self._assistant = assistant_manager

    @property
    def raw_assistant(self):
        return self._assistant

    def submit_text(self, text: str, metadata: Optional[Dict[str, Any]] = None) -> str:
        from core.unified_input_pipeline import get_unified_pipeline
        pipeline = getattr(self._assistant, "input_pipeline", None) or get_unified_pipeline()
        return pipeline.submit(source="TEXT", text=text, metadata=metadata)

    def submit_voice(self, audio: np.ndarray, metadata: Optional[Dict[str, Any]] = None) -> str:
        # Transcribe through STT engine and submit text to pipeline
        from providers.stt.stt_provider import get_active_stt_engine
        from core.unified_input_pipeline import get_unified_pipeline
        stt = get_active_stt_engine()
        res = stt.transcribe(audio)
        transcribed_text = res.text if hasattr(res, "text") else str(res)
        pipeline = getattr(self._assistant, "input_pipeline", None) or get_unified_pipeline()
        return pipeline.submit(source="VOICE", text=transcribed_text, metadata=metadata)

    def cancel_task(self, task_id: str) -> bool:
        scheduler = getattr(self._assistant, "task_scheduler", None)
        if scheduler and hasattr(scheduler, "cancel_task"):
            return scheduler.cancel_task(task_id)
        # Also interrupt speech if active
        from services.voice.speak import interrupt_speech
        interrupt_speech()
        return True

    def get_state(self) -> Dict[str, Any]:
        from core.events import get_system_state
        scheduler = getattr(self._assistant, "task_scheduler", None)
        queue_size = scheduler.get_queue_size() if scheduler and hasattr(scheduler, "get_queue_size") else 0
        active_task = scheduler.get_active_task() if scheduler and hasattr(scheduler, "get_active_task") else None
        return {
            "system_state": get_system_state(),
            "queue_size": queue_size,
            "active_task_id": getattr(active_task, "id", None) if active_task else None,
            "is_active": getattr(self._assistant, "is_active", True),
        }


_adapter_instance: Optional[AssistantAdapter] = None


def get_assistant_adapter() -> AssistantAdapter:
    global _adapter_instance
    if _adapter_instance is None:
        _adapter_instance = AssistantAdapter()
    return _adapter_instance
