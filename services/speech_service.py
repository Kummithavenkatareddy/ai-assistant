from speech.speak import speak
from speech.listen import listen, listen_quick

class SpeechService:
    """Wrapper for STT and TTS functions."""
    
    def speak(self, text: str) -> None:
        speak(text)
        
    def listen(self) -> str:
        return listen()
        
    def listen_quick(self, timeout: int = 4, phrase_time_limit: int = 4) -> str:
        return listen_quick(timeout=timeout, phrase_time_limit=phrase_time_limit)
