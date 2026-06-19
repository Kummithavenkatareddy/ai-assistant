import speech_recognition as sr
from faster_whisper import WhisperModel
import io
try:
    import pyaudio
except ImportError:
    pyaudio = None
from config.settings import WHISPER_MODEL_SIZE
from logs.logger import logger

logger.info("Initializing Speech Recognition and Whisper Model...")
# Load whisper model
whisper_model = WhisperModel(WHISPER_MODEL_SIZE, device="cpu", compute_type="int8")
recognizer = sr.Recognizer()

def listen() -> str:
    """Listens to the microphone and transcribes speech using faster-whisper."""
    if pyaudio is None:
        logger.error("PyAudio is not installed. Speech input is unavailable.")
        return ""
    with sr.Microphone() as source:
        logger.info("Adjusting for ambient noise... Please wait.")
        recognizer.adjust_for_ambient_noise(source, duration=1)
        logger.info("Listening...")
        try:
            audio = recognizer.listen(source, timeout=5, phrase_time_limit=10)
        except sr.WaitTimeoutError:
            logger.debug("Listening timed out while waiting for phrase to start")
            return ""
        except Exception as e:
            logger.error(f"Microphone error: {e}")
            return ""

    logger.info("Processing audio...")
    try:
        # Convert SpeechRecognition audio data to a file-like object for Whisper
        wav_data = audio.get_wav_data()
        audio_file = io.BytesIO(wav_data)
        
        # faster-whisper expects a file path or a binary file-like object
        segments, info = whisper_model.transcribe(audio_file, beam_size=5)
        
        transcribed_text = "".join(segment.text for segment in segments).strip()
        logger.info(f"User said: '{transcribed_text}'")
        return transcribed_text
    except Exception as e:
        logger.error(f"Speech recognition error: {e}")
        return ""


def listen_quick(timeout: int = 4, phrase_time_limit: int = 4) -> str:
    """
    Short-timeout listen for brief responses such as 'yes' or 'no'.

    Args:
        timeout:          Seconds to wait for speech to begin.
        phrase_time_limit: Max seconds to record after speech starts.

    Returns:
        Transcribed text, or '' on timeout/error.
    """
    if pyaudio is None:
        logger.error("PyAudio is not installed. Speech input is unavailable.")
        return ""
    with sr.Microphone() as source:
        recognizer.adjust_for_ambient_noise(source, duration=0.3)
        logger.info("Listening for confirmation...")
        try:
            audio = recognizer.listen(
                source, timeout=timeout, phrase_time_limit=phrase_time_limit
            )
        except sr.WaitTimeoutError:
            logger.debug("Confirmation listen timed out.")
            return ""
        except Exception as exc:
            logger.error(f"Microphone error during confirmation: {exc}")
            return ""

    try:
        wav_data = audio.get_wav_data()
        segments, _ = whisper_model.transcribe(io.BytesIO(wav_data), beam_size=1)
        text = "".join(s.text for s in segments).strip().lower()
        logger.info(f"Confirmation heard: '{text}'")
        return text
    except Exception as exc:
        logger.error(f"Confirmation transcription error: {exc}")
        return ""
