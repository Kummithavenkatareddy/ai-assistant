import pyttsx3
from logs.logger import logger

def speak(text: str):
    """Speaks the given text using pyttsx3."""
    logger.info(f"Buddy says: '{text}'")
    try:
        engine = pyttsx3.init()
        # Optional: customize voice rate and volume here
        engine.setProperty('rate', 170)
        engine.say(text)
        engine.runAndWait()
    except Exception as e:
        logger.error(f"TTS failed: {e}")
