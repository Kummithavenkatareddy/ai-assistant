import threading
from typing import Optional
from logs.logger import logger
from speech.speech_worker import get_speech_worker

def speak(text: str, completed_event: Optional[threading.Event] = None) -> None:
    """Speaks the given text asynchronously using the SpeechWorker thread."""
    logger.info(f"Buddy says (enqueued): '{text}'")
    import os
    if os.getenv("ENABLE_FRONTEND", "true").lower().strip() == "false":
        if text.strip():
            print(f"\033[96m[BUDDY]\033[0m\n{text}\n")
    get_speech_worker().speak(text, completed_event)

def interrupt_speech() -> None:
    """Interrupt any active speech immediately and flush the queue."""
    get_speech_worker().interrupt()

def cancel_speech() -> None:
    """Cancel any active speech and flush the queue."""
    get_speech_worker().cancel()

def replace_speech(text: str) -> None:
    """Stop active speech, flush queue, and speak the new text immediately."""
    get_speech_worker().replace(text)
