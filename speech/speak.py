import threading
import traceback
from typing import Optional
from logs.logger import logger
from services.tts_service import get_tts_service

def speak(text: str, completed_event: Optional[threading.Event] = None, request_id: Optional[str] = None) -> None:
    """Speaks the given text asynchronously using the TTSService worker thread."""
    if not text or not text.strip():
        logger.warning("[TTS] Discarding empty speech enqueue request.")
        if completed_event:
            completed_event.set()
        return

    logger.info(f"Sam says (enqueued): '{text}'")
    import os
    if os.getenv("ENABLE_FRONTEND", "true").lower().strip() == "false":
        print(f"\033[96m[SAM]\033[0m\n{text}\n")
    get_tts_service().speak(text, request_id=request_id, completed_event=completed_event)

def interrupt_speech() -> None:
    """Interrupt any active speech immediately and flush the queue."""
    caller_stack = traceback.extract_stack(limit=3)
    caller_info = f"{caller_stack[-2].filename}:{caller_stack[-2].lineno}:{caller_stack[-2].name}" if len(caller_stack) >= 2 else "unknown"
    logger.info(f"[TTS][INTERRUPT_REQUESTED] source=speak.interrupt_speech caller_thread={threading.current_thread().name} caller={caller_info}")
    get_tts_service().interrupt()

def cancel_speech() -> None:
    """Cancel any active speech and flush the queue."""
    caller_stack = traceback.extract_stack(limit=3)
    caller_info = f"{caller_stack[-2].filename}:{caller_stack[-2].lineno}:{caller_stack[-2].name}" if len(caller_stack) >= 2 else "unknown"
    logger.info(f"[TTS][INTERRUPT_REQUESTED] source=speak.cancel_speech caller_thread={threading.current_thread().name} caller={caller_info}")
    get_tts_service().interrupt()

def replace_speech(text: str) -> None:
    """Stop active speech, flush queue, and speak the new text immediately."""
    logger.info(f"[TTS][INTERRUPT_REQUESTED] source=speak.replace_speech caller_thread={threading.current_thread().name}")
    tts = get_tts_service()
    tts.interrupt()
    tts.speak(text)
