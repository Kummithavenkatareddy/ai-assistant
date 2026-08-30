import threading
from typing import Optional
from logs.logger import logger
from services.tts_service import get_tts_service

def speak(text: str, completed_event: Optional[threading.Event] = None) -> None:
    """Speaks the given text asynchronously using the TTSService worker thread."""
    logger.info(f"Buddy says (enqueued): '{text}'")
    import os
    if os.getenv("ENABLE_FRONTEND", "true").lower().strip() == "false":
        if text.strip():
            print(f"\033[96m[BUDDY]\033[0m\n{text}\n")
    get_tts_service().speak(text, completed_event)

def interrupt_speech() -> None:
    """Interrupt any active speech immediately and flush the queue."""
    get_tts_service().interrupt()

def cancel_speech() -> None:
    """Cancel any active speech and flush the queue."""
    get_tts_service().interrupt()

def replace_speech(text: str) -> None:
    """Stop active speech, flush queue, and speak the new text immediately."""
    tts = get_tts_service()
    tts.interrupt()
    tts.speak(text)
