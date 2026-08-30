import queue
import threading
from typing import Optional
from logs.logger import logger
from services.tts_service import get_tts_service

class SpeechWorker:
    """Compatibility wrapper delegating to TTSService's persistent SAPI worker thread."""
    
    def __init__(self):
        self.tts = get_tts_service()

    def speak(self, text: str, completed_event: Optional[threading.Event] = None) -> None:
        self.tts.speak(text, completed_event)

    def is_speaking_or_queued(self) -> bool:
        return self.tts.is_speaking_or_queued()

    def interrupt(self) -> None:
        self.tts.interrupt()

    def cancel(self) -> None:
        self.tts.interrupt()

    def replace(self, text: str) -> None:
        self.tts.interrupt()
        self.tts.speak(text)


_worker: Optional[SpeechWorker] = None

def get_speech_worker() -> SpeechWorker:
    global _worker
    if _worker is None:
        _worker = SpeechWorker()
    return _worker
