import threading
from typing import Optional
from speech.speak import speak
from speech.listen import listen, listen_quick, last_metrics

class SpeechService:
    """Wrapper for STT and TTS functions."""
    
    def speak(self, text: str, completed_event: Optional[threading.Event] = None) -> None:
        speak(text, completed_event)
        
    def listen(self) -> str:
        return listen()
        
    def listen_quick(self, timeout: int = 4, phrase_time_limit: int = 4) -> str:
        return listen_quick(timeout=timeout, phrase_time_limit=phrase_time_limit)

    def is_speaking_or_queued(self) -> bool:
        """Checks if the background TTS speaker is actively speaking or has items queued."""
        from speech.speech_worker import get_speech_worker
        return get_speech_worker().is_speaking_or_queued()

    def get_last_metrics(self) -> dict:
        """Retrieve the VAD speech capture and Whisper transcription durations."""
        return last_metrics
