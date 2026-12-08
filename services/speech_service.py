import threading
from typing import Optional
from interaction.voice.speak import speak
from interaction.voice.listen import listen, listen_quick, last_metrics
from services.tts_service import get_tts_service

class SpeechService:
    """Wrapper for STT and TTS functions."""
    
    def speak(
        self,
        text: str,
        completed_event: Optional[threading.Event] = None,
        request_id: Optional[str] = None,
        session_id: Optional[str] = None,
        response_generation: Optional[int] = None,
    ) -> None:
        if request_id is not None or session_id is not None or response_generation is not None:
            speak(
                text,
                completed_event,
                request_id=request_id,
                session_id=session_id,
                response_generation=response_generation,
            )
            return
        speak(text, completed_event)
        
    def interrupt(self) -> None:
        get_tts_service().interrupt()

    def listen(self) -> str:
        return listen()
        
    def listen_quick(self, timeout: int = 4, phrase_time_limit: int = 4) -> str:
        return listen_quick(timeout=timeout, phrase_time_limit=phrase_time_limit)

    def is_speaking_or_queued(self) -> bool:
        """Checks if the background TTS speaker is actively speaking or has items queued."""
        return get_tts_service().is_speaking_or_queued()

    def get_last_metrics(self) -> dict:
        """Retrieve the VAD speech capture and Whisper transcription durations."""
        return last_metrics

    def get_last_stt_confidence(self) -> str:
        """Retrieve the STT confidence rating ('HIGH', 'MEDIUM', 'LOW')."""
        return last_metrics.get("confidence", "HIGH")

    def stop(self) -> None:
        """Stops the underlying speech services."""
        try:
            get_tts_service().stop()
        except Exception:
            pass
